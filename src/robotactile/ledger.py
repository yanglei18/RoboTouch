"""Single-host transactional control plane. Workers never open this DB over NFS.

One complete group is committed in one transaction. Leases cannot expire into
duplicate work: loss of heartbeat fences a lane until cleanup is confirmed.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from dataclasses import asdict, replace
from pathlib import Path

from robotactile.protocol import (
    FrozenProtocol,
    GroupKey,
    canonical_json,
    require_sha256,
)
from robotactile.results import (
    CleanupReceipt,
    ConditionResult,
    ExecutionBinding,
    ExecutionOwner,
    Failure,
    FailureKind,
    validate_group,
)
from robotactile.retry import QueueRecoveryPolicy, RetryPolicy


class LeaseConflict(RuntimeError):
    """Accepted, owned, blocked, cooling-down or occupied-lane work cannot be claimed."""


class Ledger:
    def __init__(
        self, path: Path, protocol: FrozenProtocol, *, readonly: bool = False
    ) -> None:
        self.protocol = protocol
        self.db = (
            sqlite3.connect(
                path.resolve().as_uri() + "?mode=ro",
                uri=True,
                timeout=30,
                check_same_thread=False,
            )
            if readonly
            else sqlite3.connect(path, timeout=30, check_same_thread=False)
        )
        self.db.row_factory = sqlite3.Row
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2, 3, 4):
            self.db.close()
            raise ValueError("unsupported future ledger schema version")
        self._schema_version = version
        if readonly:
            row = self.db.execute(
                "SELECT document FROM protocols WHERE hash=?", (protocol.sha256,)
            ).fetchone()
            if row is None or row[0] != protocol.canonical:
                self.db.close()
                raise ValueError(
                    "this ledger has no matching protocol; no invented zero-progress view"
                )
            return
        self.db.execute("PRAGMA foreign_keys=ON")
        if version < 4:
            self._migrate()
        self._schema_version = 4
        row = self.db.execute(
            "SELECT document FROM protocols WHERE hash=?", (protocol.sha256,)
        ).fetchone()
        if row is None:
            with self.db:
                self.db.execute(
                    "INSERT OR IGNORE INTO protocols VALUES (?,?)",
                    (protocol.sha256, protocol.canonical),
                )
        elif row[0] != protocol.canonical:
            self.db.close()
            raise ValueError("stored protocol does not match frozen document")

    def _migrate(self) -> None:
        """Upgrade once; ordinary connections never perform schema writes."""
        self.db.execute("PRAGMA journal_mode=WAL")
        try:
            self.db.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS protocols (hash TEXT PRIMARY KEY, document TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS attempts (
              id TEXT PRIMARY KEY, group_key TEXT NOT NULL, protocol TEXT NOT NULL,
              binding TEXT NOT NULL, binding_hash TEXT NOT NULL, host TEXT NOT NULL, gpu INTEGER NOT NULL,
              state TEXT NOT NULL, updated REAL NOT NULL, retry_after REAL, failure TEXT, results TEXT,
              output_uri TEXT NOT NULL UNIQUE);
            DROP INDEX IF EXISTS active_group;
            CREATE UNIQUE INDEX active_group ON attempts(group_key)
              WHERE state IN ('running','fenced','finalizing');
            CREATE TABLE IF NOT EXISTS accepted (
              group_key TEXT PRIMARY KEY, protocol TEXT NOT NULL, attempt_id TEXT NOT NULL UNIQUE
              REFERENCES attempts(id));
            CREATE TABLE IF NOT EXISTS events (
              sequence INTEGER PRIMARY KEY AUTOINCREMENT, protocol TEXT NOT NULL,
              attempt_id TEXT, event TEXT NOT NULL, timestamp REAL NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS supervised_executions (
              attempt_id TEXT PRIMARY KEY REFERENCES attempts(id), owner TEXT NOT NULL,
              receipt TEXT, candidate_results TEXT, original_failure TEXT, retry_policy TEXT);
            CREATE TABLE IF NOT EXISTS publications (
              attempt_id TEXT PRIMARY KEY REFERENCES attempts(id),
              validator_sha256 TEXT NOT NULL, package_sha256 TEXT, results TEXT, failure TEXT);
        """)
            attempt_columns = {
                row["name"] for row in self.db.execute("PRAGMA table_info(attempts)")
            }
            if "slot" not in attempt_columns:
                self.db.execute(
                    "ALTER TABLE attempts ADD COLUMN slot INTEGER NOT NULL DEFAULT 0"
                )
            self.db.execute("DROP INDEX IF EXISTS active_lane")
            self.db.execute(
                "CREATE UNIQUE INDEX active_lane ON attempts(host,gpu,slot) "
                "WHERE state IN ('running','fenced')"
            )
            columns = {
                row["name"]
                for row in self.db.execute("PRAGMA table_info(publications)")
            }
            for name, kind in (
                ("source", "TEXT"),
                ("receipt", "TEXT"),
                ("status", "TEXT"),
                ("error", "TEXT"),
                ("retry_after", "REAL"),
                ("failure_count", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in columns:
                    self.db.execute(
                        f"ALTER TABLE publications ADD COLUMN {name} {kind}"
                    )
            if self._schema_version < 3:
                self.db.execute(
                    "UPDATE publications SET status='published' WHERE package_sha256 IS NOT NULL"
                )
            self.db.execute("PRAGMA user_version=4")
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Ledger:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _event(
        self, event: str, attempt: str | None, payload: object, now: float
    ) -> None:
        self.db.execute(
            "INSERT INTO events(protocol,attempt_id,event,timestamp,payload) VALUES(?,?,?,?,?)",
            (self.protocol.sha256, attempt, event, now, canonical_json(payload)),
        )

    def claim(
        self,
        binding: ExecutionBinding,
        *,
        now: float | None = None,
        allocation: dict | None = None,
    ) -> None:
        now = time.time() if now is None else now
        slot = allocation.get("slot", 0) if allocation is not None else 0
        if type(slot) is not int or slot < 0:
            raise ValueError("nonnegative integer allocation slot required")
        if binding.key not in self.protocol.group_keys():
            raise ValueError("group not in frozen cohort")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute(
                "SELECT 1 FROM accepted WHERE group_key=?", (binding.key.token,)
            ).fetchone():
                raise LeaseConflict("accepted groups must never rerun")
            previous = self.db.execute(
                "SELECT state,retry_after FROM attempts WHERE group_key=? ORDER BY rowid DESC LIMIT 1",
                (binding.key.token,),
            ).fetchone()
            if previous and (
                previous["state"] not in {"retryable", "revoked"}
                or (
                    previous["retry_after"] is not None
                    and previous["retry_after"] > now
                )
            ):
                raise LeaseConflict(
                    "previous attempt is owned, blocked, or cooling down"
                )
            try:
                self.db.execute(
                    "INSERT INTO attempts "
                    "(id,group_key,protocol,binding,binding_hash,host,gpu,state,updated,"
                    "retry_after,failure,results,output_uri,slot) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        binding.attempt_id,
                        binding.key.token,
                        self.protocol.sha256,
                        canonical_json(asdict(binding)),
                        binding.sha256,
                        binding.host,
                        binding.gpu,
                        "running",
                        now,
                        None,
                        None,
                        None,
                        binding.output_uri,
                        slot,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise LeaseConflict(
                    "attempt id, group, lane or output location already owned"
                ) from exc
            self._event("claimed", binding.attempt_id, asdict(binding), now)
            if allocation is not None:
                # Coordinator metadata and the scientific claim share this
                # transaction. A lost reply cannot leave an ownerless claim.
                self.db.execute(
                    "INSERT INTO queue_allocations(attempt_id,document) VALUES (?,?)",
                    (binding.attempt_id, canonical_json(allocation)),
                )

    def revoke_unlaunched(self, binding: ExecutionBinding, *, reason: str) -> None:
        """Retain an exact claim's history, only before any execution evidence exists."""
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("explicit claim relocation reason required")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._owned(binding)
            publication = self.db.execute(
                "SELECT * FROM publications WHERE attempt_id=?", (binding.attempt_id,)
            ).fetchone()
            publication_evidence = publication and (
                publication["status"] not in {None, "required"}
                or any(
                    publication[field] is not None
                    for field in (
                        "receipt",
                        "source",
                        "package_sha256",
                        "results",
                        "failure",
                        "error",
                        "retry_after",
                    )
                )
                or publication["failure_count"] != 0
            )
            if (
                row["results"] is not None
                or row["failure"] is not None
                or publication_evidence
                or self.db.execute(
                    "SELECT 1 FROM supervised_executions WHERE attempt_id=?",
                    (binding.attempt_id,),
                ).fetchone()
            ):
                raise LeaseConflict(
                    "execution/publication evidence prevents claim revocation"
                )
            now = time.time()
            self.db.execute(
                "DELETE FROM publications WHERE attempt_id=?", (binding.attempt_id,)
            )
            self.db.execute(
                "UPDATE attempts SET state='revoked',updated=? WHERE id=?",
                (now, binding.attempt_id),
            )
            self._event(
                "revoked_unlaunched",
                binding.attempt_id,
                {"binding_sha256": binding.sha256, "reason": reason, "updated_at": now},
                now,
            )

    def schedule_recovery(
        self,
        binding: ExecutionBinding,
        policy: QueueRecoveryPolicy,
        *,
        authorized_code: str | None = None,
        operator_authorized: bool = False,
        authorized_next_attempt: int | None = None,
        now: float | None = None,
    ) -> bool:
        """Admit an original published, cleaned failure; never alter its evidence."""
        now = time.time() if now is None else now
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            reason, delay = self._recovery_decision(
                binding, policy, authorized_code, operator_authorized=operator_authorized,
                authorized_next_attempt=authorized_next_attempt,
            )
            row = self.db.execute(
                "SELECT * FROM attempts WHERE id=?", (binding.attempt_id,)
            ).fetchone()
            if reason is not None:
                if (
                    reason in {"repeated_failure_code", "attempt_budget_exhausted"}
                    and row["state"] == "retryable"
                ):
                    self.db.execute(
                        "UPDATE attempts SET state='blocked',retry_after=NULL,updated=? WHERE id=?",
                        (now, binding.attempt_id),
                    )
                    self._event(
                        "queue_recovery_blocked",
                        binding.attempt_id,
                        {"reason": reason},
                        now,
                    )
                return False
            failure = Failure.from_dict(json.loads(row["failure"]))
            if row["state"] == "blocked":
                self.db.execute(
                    "UPDATE attempts SET state='retryable',retry_after=?,updated=? WHERE id=?",
                    (now + delay, now, binding.attempt_id),
                )
                self._event(
                    "queue_recovery_scheduled",
                    binding.attempt_id,
                    {
                        "failure_code": failure.code,
                        "authorized_code": authorized_code,
                        "operator_authorized": operator_authorized,
                        "authorized_next_attempt": authorized_next_attempt,
                        "policy": {
                            **asdict(policy),
                            "retryable_codes": sorted(policy.retryable_codes),
                        },
                    },
                    now,
                )
            return True

    def _recovery_decision(
        self,
        binding: ExecutionBinding,
        policy: QueueRecoveryPolicy,
        authorized_code: str | None = None,
        *,
        operator_authorized: bool = False,
        authorized_next_attempt: int | None = None,
    ) -> tuple[str | None, float | None]:
        """Read-only admission shared by scheduling and public explanations."""
        row = self.db.execute(
            "SELECT * FROM attempts WHERE id=?", (binding.attempt_id,)
        ).fetchone()
        if not row:
            return "attempt_missing", None
        if (
            row["protocol"] != self.protocol.sha256
            or row["binding_hash"] != binding.sha256
        ):
            return "binding_mismatch", None
        latest = self.db.execute(
            "SELECT id FROM attempts WHERE group_key=? ORDER BY rowid DESC LIMIT 1",
            (binding.key.token,),
        ).fetchone()
        if not latest or latest[0] != binding.attempt_id:
            return "not_latest_attempt", None
        if row["state"] not in {"blocked", "retryable"}:
            return "attempt_state_ineligible", None
        if not row["failure"]:
            return "failure_missing", None
        if self.db.execute(
            "SELECT 1 FROM accepted WHERE group_key=?", (binding.key.token,)
        ).fetchone():
            return "group_already_accepted", None
        saved = self.db.execute(
            "SELECT * FROM supervised_executions WHERE attempt_id=?",
            (binding.attempt_id,),
        ).fetchone()
        publication = self.db.execute(
            "SELECT * FROM publications WHERE attempt_id=?", (binding.attempt_id,)
        ).fetchone()
        if not saved:
            return "execution_owner_missing", None
        if not saved["receipt"]:
            return "cleanup_receipt_missing", None
        if not publication:
            return "publication_missing", None
        if publication["status"] != "published":
            return "publication_not_published", None
        if not publication["package_sha256"]:
            return "publication_package_missing", None
        receipt = CleanupReceipt.from_dict(json.loads(saved["receipt"]))
        if not receipt.verified:
            return "cleanup_unverified", None
        if receipt.gpu_healthy is not True:
            return "gpu_health_unverified", None
        if (
            receipt.owner != ExecutionOwner.from_dict(json.loads(saved["owner"]))
            or receipt.owner.binding_sha256 != binding.sha256
        ):
            return "cleanup_owner_mismatch", None
        if publication["receipt"] != saved["receipt"]:
            return "publication_receipt_mismatch", None
        count = self.db.execute(
            "SELECT count(*) FROM attempts WHERE group_key=? AND state!='revoked'",
            (binding.key.token,),
        ).fetchone()[0]
        failure = Failure.from_dict(json.loads(row["failure"]))
        # A grant belongs to this exact latest binding, never to future failures.
        # Only the explicitly numbered next attempt can bypass the usual cap
        # and repeated-failure stop; all publication/cleanup gates above remain.
        one_time_override = authorized_next_attempt is not None
        if one_time_override and (
            not operator_authorized
            or type(authorized_next_attempt) is not int
            or not 2 <= authorized_next_attempt <= 10
            or authorized_next_attempt != count + 1
        ):
            return "operator_attempt_ordinal_mismatch", None
        effective_policy = (
            replace(policy, max_attempts=max(policy.max_attempts, authorized_next_attempt))
            if authorized_next_attempt is not None else policy
        )
        delay = effective_policy.delay(
            failure, count, authorized_code=authorized_code,
            operator_authorized=operator_authorized,
            authorized_next_attempt=authorized_next_attempt,
        )
        prior = self.db.execute(
            "SELECT failure FROM attempts WHERE group_key=? AND id!=? AND state!='revoked' AND failure IS NOT NULL ORDER BY rowid DESC LIMIT 1",
            (binding.key.token, binding.attempt_id),
        ).fetchone()
        repeated = bool(prior and json.loads(prior["failure"])["code"] == failure.code)
        if repeated and not one_time_override:
            return "repeated_failure_code", None
        if count >= effective_policy.max_attempts:
            return "attempt_budget_exhausted", None
        if not policy.enabled:
            return "recovery_disabled", None
        if delay is None:
            if failure.kind is FailureKind.DETERMINISTIC or (
                failure.kind is FailureKind.PROTOCOL
                and failure.code == "condition_artifact_missing"
                and policy.allow_authorized_operator_interruptions
            ):
                return (
                    "authorization_required"
                    if authorized_code is None
                    else "authorization_code_mismatch",
                    None,
                )
            return "failure_not_retryable", None
        return None, delay

    def recovery_blocker(
        self,
        binding: ExecutionBinding,
        policy: QueueRecoveryPolicy,
        *,
        authorized_code: str | None = None,
        operator_authorized: bool = False,
        authorized_next_attempt: int | None = None,
    ) -> str | None:
        """Admission denial, never authorization to release a physical owner."""
        return self._recovery_decision(
            binding, policy, authorized_code, operator_authorized=operator_authorized,
            authorized_next_attempt=authorized_next_attempt,
        )[0]

    def _owned(self, binding: ExecutionBinding) -> sqlite3.Row:
        row = self.db.execute(
            "SELECT * FROM attempts WHERE id=?", (binding.attempt_id,)
        ).fetchone()
        if (
            not row
            or row["protocol"] != self.protocol.sha256
            or row["binding_hash"] != binding.sha256
            or row["state"] != "running"
        ):
            raise LeaseConflict("stale or foreign execution binding")
        return row

    def _cooperative_only(self, binding: ExecutionBinding) -> None:
        if self.db.execute(
            "SELECT 1 FROM supervised_executions WHERE attempt_id=?",
            (binding.attempt_id,),
        ).fetchone():
            raise LeaseConflict("supervised attempts require typed reconcile receipts")

    def bind_execution(self, binding: ExecutionBinding, owner: ExecutionOwner) -> None:
        """Bind once before launching. Rebinding cannot change any identity field."""
        if (
            not isinstance(owner, ExecutionOwner)
            or owner.binding_sha256 != binding.sha256
        ):
            raise ValueError("owner does not match execution binding")
        encoded = canonical_json(asdict(owner))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT owner FROM supervised_executions WHERE attempt_id=?",
                (binding.attempt_id,),
            ).fetchone()
            if row:
                if row[0] != encoded:
                    raise LeaseConflict("execution owner is immutable")
                self.recovery_binding(binding.attempt_id)
                return
            self._owned(binding)
            self.db.execute(
                "INSERT INTO supervised_executions(attempt_id,owner) VALUES(?,?)",
                (binding.attempt_id, encoded),
            )
            self._event(
                "execution_bound", binding.attempt_id, asdict(owner), time.time()
            )

    def execution_owner(self, binding: ExecutionBinding) -> ExecutionOwner:
        if self.recovery_binding(binding.attempt_id) != binding:
            raise LeaseConflict("foreign execution binding")
        row = (
            self.db.execute(
                "SELECT owner FROM supervised_executions WHERE attempt_id=?",
                (binding.attempt_id,),
            ).fetchone()
            if self._schema_version
            else None
        )
        if row is None:
            raise LeaseConflict("attempt has no supervised execution owner")
        return ExecutionOwner.from_dict(json.loads(row[0]))

    def require_publication(
        self, binding: ExecutionBinding, validator_sha256: str
    ) -> None:
        """Select the trusted controller validator before dispatch; never a worker flag."""
        require_sha256(validator_sha256)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            old = self.db.execute(
                "SELECT validator_sha256 FROM publications WHERE attempt_id=?",
                (binding.attempt_id,),
            ).fetchone()
            if old:
                if (
                    old[0] != validator_sha256
                    or self.recovery_binding(binding.attempt_id) != binding
                ):
                    raise LeaseConflict("publication validator is immutable")
                return
            self._owned(binding)
            self.db.execute(
                "INSERT INTO publications(attempt_id,validator_sha256) VALUES (?,?)",
                (binding.attempt_id, validator_sha256),
            )

    def queue_publication(
        self, binding: ExecutionBinding, receipt: CleanupReceipt, source: Path | None
    ) -> None:
        """Durably hand off one cleaned attempt, releasing only its physical lane."""
        if not isinstance(receipt, CleanupReceipt) or not receipt.verified:
            raise ValueError("verified typed cleanup receipt required")
        if source is not None and (
            not isinstance(source, Path) or not source.is_absolute()
        ):
            raise ValueError("publication source must be an absolute Path or None")
        encoded = canonical_json(asdict(receipt))
        source_text = str(source) if source is not None else None
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.execution_owner(binding) != receipt.owner:
                raise LeaseConflict("receipt owner identity mismatch")
            publication = self.db.execute(
                "SELECT * FROM publications WHERE attempt_id=?", (binding.attempt_id,)
            ).fetchone()
            if publication is None:
                raise LeaseConflict(
                    "publication validator was not selected before launch"
                )
            if publication["receipt"] is not None:
                if (publication["receipt"], publication["source"]) != (
                    encoded,
                    source_text,
                ):
                    raise LeaseConflict("queued publication intent is immutable")
                return
            attempt = self.db.execute(
                "SELECT state FROM attempts WHERE id=?", (binding.attempt_id,)
            ).fetchone()
            if attempt["state"] not in ("running", "fenced"):
                raise LeaseConflict("cannot queue a terminal attempt")
            saved = self.db.execute(
                "SELECT receipt FROM supervised_executions WHERE attempt_id=?",
                (binding.attempt_id,),
            ).fetchone()[0]
            if saved:
                previous = CleanupReceipt.from_dict(json.loads(saved))
                if receipt.observed_at < previous.observed_at:
                    raise LeaseConflict("stale cleanup observation")
                if previous.verified and saved != encoded:
                    raise LeaseConflict("verified cleanup receipt is immutable")
            self.db.execute(
                "UPDATE publications SET source=?,receipt=?,status=?,error=NULL,retry_after=NULL "
                "WHERE attempt_id=?",
                (
                    source_text,
                    encoded,
                    "published" if publication["package_sha256"] else "queued",
                    binding.attempt_id,
                ),
            )
            self.db.execute(
                "UPDATE supervised_executions SET receipt=? WHERE attempt_id=?",
                (encoded, binding.attempt_id),
            )
            now = time.time()
            self.db.execute(
                "UPDATE attempts SET state='finalizing',updated=? WHERE id=?",
                (now, binding.attempt_id),
            )
            self._event(
                "publication_queued",
                binding.attempt_id,
                {"receipt_sha256": receipt.sha256},
                now,
            )

    def publication_jobs(self) -> list[dict]:
        """Pending original attempts, including durable packages awaiting commit."""
        if self._schema_version < 3:
            return []
        rows = self.db.execute(
            "SELECT p.*,a.binding FROM publications p JOIN attempts a ON a.id=p.attempt_id "
            "WHERE a.protocol=? AND a.state='finalizing' ORDER BY a.rowid",
            (self.protocol.sha256,),
        ).fetchall()
        return [
            {
                **dict(row),
                "binding": ExecutionBinding.from_dict(json.loads(row["binding"])),
                "receipt": CleanupReceipt.from_dict(json.loads(row["receipt"])),
                "source": Path(row["source"]) if row["source"] is not None else None,
            }
            for row in rows
        ]

    def publication_error(
        self,
        binding: ExecutionBinding,
        error: str,
        retry_after: float | None = None,
        *,
        count_failure: bool = True,
    ) -> None:
        """Block or defer publication without changing scientific attempt eligibility."""
        if not isinstance(error, str) or not error.strip():
            raise ValueError("publication error must be nonempty")
        if type(count_failure) is not bool:
            raise ValueError("count_failure must be an explicit boolean")
        if retry_after is not None and (
            type(retry_after) not in (int, float) or not math.isfinite(retry_after)
        ):
            raise ValueError("finite publication retry time required")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.execution_owner(binding)
            row = self.db.execute(
                "SELECT p.status,a.state FROM publications p JOIN attempts a ON a.id=p.attempt_id "
                "WHERE p.attempt_id=?",
                (binding.attempt_id,),
            ).fetchone()
            if (
                not row
                or row["state"] != "finalizing"
                or row["status"] not in ("queued", "retry_wait", "blocked", "published")
            ):
                raise LeaseConflict("only unfinished publication can record an error")
            status = "blocked" if retry_after is None else "retry_wait"
            self.db.execute(
                "UPDATE publications SET status=?,error=?,retry_after=?,"
                "failure_count=failure_count+? WHERE attempt_id=?",
                (status, error, retry_after, int(count_failure), binding.attempt_id),
            )
            self._event(
                "publication_error",
                binding.attempt_id,
                {"status": status, "error": error, "count_failure": count_failure},
                time.time(),
            )

    def publication_retry(self, binding: ExecutionBinding) -> None:
        """Advance only an explicitly deferred publication, never rerun a rollout."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.execution_owner(binding)
            row = self.db.execute(
                "SELECT p.status,p.retry_after,a.state FROM publications p "
                "JOIN attempts a ON a.id=p.attempt_id WHERE p.attempt_id=?",
                (binding.attempt_id,),
            ).fetchone()
            now = time.time()
            if not row or row["state"] != "finalizing" or row["status"] != "retry_wait":
                raise LeaseConflict("only retry_wait publication can retry")
            if row["retry_after"] > now:
                # Node clocks and cached RPC snapshots may be ahead of this
                # writer. Keep the original deferred publication until due;
                # this is a normal wait, not a lost execution lease.
                return
            self.db.execute(
                "UPDATE publications SET status='queued',error=NULL,retry_after=NULL WHERE attempt_id=?",
                (binding.attempt_id,),
            )
            self._event("publication_retry", binding.attempt_id, {}, now)

    def record_publication(
        self,
        binding: ExecutionBinding,
        *,
        package_sha256: str,
        validator_sha256: str,
        results: tuple[ConditionResult, ...],
        failure: Failure | None,
    ) -> None:
        """Register an already durable controller publication, not a worker digest.

        File verification and provenance of the validator are controller duties.
        This immutable record makes subsequent ledger reconciliation idempotent.
        """
        require_sha256(package_sha256)
        require_sha256(validator_sha256)
        if any(r.binding_sha256 != binding.sha256 for r in results):
            raise ValueError("publication results belong to another attempt")
        encoded = (
            package_sha256,
            canonical_json([asdict(r) for r in results]),
            canonical_json(asdict(failure)) if failure else None,
        )
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.execution_owner(binding)
            row = self.db.execute(
                "SELECT * FROM publications WHERE attempt_id=?", (binding.attempt_id,)
            ).fetchone()
            if not row or row["validator_sha256"] != validator_sha256:
                raise LeaseConflict(
                    "publication validator was not selected before launch"
                )
            if row["package_sha256"]:
                if (row["package_sha256"], row["results"], row["failure"]) != encoded:
                    raise LeaseConflict(
                        "published package and validation are immutable"
                    )
                if row["status"] != "published":
                    self.db.execute(
                        "UPDATE publications SET status='published',error=NULL,retry_after=NULL "
                        "WHERE attempt_id=?",
                        (binding.attempt_id,),
                    )
                return
            state = self.db.execute(
                "SELECT state FROM attempts WHERE id=?", (binding.attempt_id,)
            ).fetchone()[0]
            if state not in ("running", "fenced", "finalizing"):
                raise LeaseConflict("cannot add a publication to a terminal attempt")
            self.db.execute(
                "UPDATE publications SET package_sha256=?,results=?,failure=?,status='published',"
                "error=NULL,retry_after=NULL WHERE attempt_id=?",
                (*encoded, binding.attempt_id),
            )
            self._event(
                "published",
                binding.attempt_id,
                {
                    "package_sha256": package_sha256,
                    "validator_sha256": validator_sha256,
                },
                time.time(),
            )

    def reconcile(
        self,
        binding: ExecutionBinding,
        receipt: CleanupReceipt,
        *,
        results: tuple[ConditionResult, ...] | None = None,
        failure: Failure | None = None,
        retry: RetryPolicy | None = None,
        now: float | None = None,
    ) -> str:
        """Finalize original evidence after node cleanup, without rerunning work.

        The caller is a trusted controller. Receipt hashes do not authenticate
        probes; durable OS invocation evidence belongs to the node supervisor.
        """
        if not isinstance(receipt, CleanupReceipt):
            raise ValueError("typed cleanup receipt required")
        now = time.time() if now is None else now
        if type(now) not in (int, float) or not math.isfinite(now):
            raise ValueError("reconciliation time must be finite")
        if results is not None and (
            not isinstance(results, tuple)
            or any(
                not isinstance(r, ConditionResult) or r.binding_sha256 != binding.sha256
                for r in results
            )
        ):
            raise ValueError("typed original-attempt results required")
        if failure is not None and not isinstance(failure, Failure):
            raise ValueError("typed failure required")
        if retry is not None and not isinstance(retry, RetryPolicy):
            raise ValueError("typed retry policy required")
        supplied = {
            "candidate_results": None
            if results is None
            else canonical_json([asdict(r) for r in results]),
            "original_failure": None
            if failure is None
            else canonical_json(asdict(failure)),
            "retry_policy": None
            if retry is None
            else canonical_json(
                {
                    "max_attempts": retry.max_attempts,
                    "base_delay_s": retry.base_delay_s,
                    "retryable_codes": sorted(retry.retryable_codes),
                }
            ),
        }
        encoded_receipt = canonical_json(asdict(receipt))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            owner = self.execution_owner(binding)
            if owner != receipt.owner:
                raise LeaseConflict("receipt owner identity mismatch")
            row = self.db.execute(
                "SELECT * FROM attempts WHERE id=?", (binding.attempt_id,)
            ).fetchone()
            latest = self.db.execute(
                "SELECT id FROM attempts WHERE group_key=? ORDER BY rowid DESC LIMIT 1",
                (binding.key.token,),
            ).fetchone()
            if latest[0] != binding.attempt_id:
                raise LeaseConflict("stale execution cannot reconcile")
            saved = self.db.execute(
                "SELECT * FROM supervised_executions WHERE attempt_id=?",
                (binding.attempt_id,),
            ).fetchone()
            terminal = row["state"] not in ("running", "fenced", "finalizing")
            for field, value in supplied.items():
                if (
                    value is not None
                    and (saved[field] is not None or terminal)
                    and value != saved[field]
                ):
                    raise LeaseConflict("original reconciliation evidence is immutable")
            if terminal:
                if saved["receipt"] != encoded_receipt:
                    raise LeaseConflict("terminal receipt is immutable")
                return row["state"]
            if (
                saved["receipt"]
                and receipt.observed_at < json.loads(saved["receipt"])["observed_at"]
            ):
                raise LeaseConflict("stale cleanup observation")
            evidence = {
                field: saved[field] if saved[field] is not None else value
                for field, value in supplied.items()
            }
            publication = self.db.execute(
                "SELECT * FROM publications WHERE attempt_id=?", (binding.attempt_id,)
            ).fetchone()
            if (
                publication
                and publication["receipt"] is not None
                and publication["receipt"] != encoded_receipt
            ):
                raise LeaseConflict("queued cleanup receipt is immutable")
            if receipt.verified and publication:
                if not publication["package_sha256"]:
                    raise LeaseConflict(
                        "durable independently validated publication required"
                    )
                if (evidence["candidate_results"], evidence["original_failure"]) != (
                    publication["results"],
                    publication["failure"],
                ):
                    raise LeaseConflict(
                        "reconciliation must use the published validation"
                    )
            if (
                row["state"] != "finalizing"
                and saved["receipt"] == encoded_receipt
                and all(evidence[field] == saved[field] for field in evidence)
            ):
                return row["state"]
            records = tuple(
                ConditionResult(**r)
                for r in json.loads(evidence["candidate_results"] or "[]")
            )
            raw_failure = (
                json.loads(evidence["original_failure"])
                if evidence["original_failure"]
                else None
            )
            original = (
                Failure(
                    **{
                        **raw_failure,
                        "kind": FailureKind(raw_failure["kind"]),
                        "details": tuple(raw_failure["details"]),
                    }
                )
                if raw_failure
                else None
            )
            errors = validate_group(self.protocol, binding, records)
            delay = None
            if not receipt.verified:
                state = "fenced"
            elif not errors and (
                original is None or original.kind is FailureKind.CLEANUP
            ):
                state = "accepted"
            else:
                state = "blocked"
                if original is not None and evidence["retry_policy"]:
                    policy = json.loads(evidence["retry_policy"])
                    policy["retryable_codes"] = frozenset(policy["retryable_codes"])
                    count = self.db.execute(
                        "SELECT count(*) FROM attempts WHERE group_key=?",
                        (binding.key.token,),
                    ).fetchone()[0]
                    delay = RetryPolicy(**policy).delay(
                        original, count, cleanup_confirmed=True
                    )
                    if delay is not None:
                        state = "retryable"
            self.db.execute(
                "UPDATE supervised_executions SET receipt=?,candidate_results=?,original_failure=?,retry_policy=? WHERE attempt_id=?",
                (
                    encoded_receipt,
                    evidence["candidate_results"],
                    evidence["original_failure"],
                    evidence["retry_policy"],
                    binding.attempt_id,
                ),
            )
            self.db.execute(
                "UPDATE attempts SET state=?,updated=?,retry_after=?,failure=?,results=? WHERE id=?",
                (
                    state,
                    now,
                    now + delay if delay is not None else None,
                    evidence["original_failure"],
                    evidence["candidate_results"],
                    binding.attempt_id,
                ),
            )
            if state == "accepted":
                self.db.execute(
                    "INSERT INTO accepted VALUES(?,?,?)",
                    (binding.key.token, self.protocol.sha256, binding.attempt_id),
                )
            self._event(
                state,
                binding.attempt_id,
                {"receipt_sha256": receipt.sha256, "errors": errors},
                now,
            )
            return state

    def heartbeat(self, binding: ExecutionBinding, *, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._owned(binding)
            self.db.execute(
                "UPDATE attempts SET updated=? WHERE id=?", (now, binding.attempt_id)
            )
            self._event("heartbeat", binding.attempt_id, {}, now)

    def complete(
        self,
        binding: ExecutionBinding,
        results: tuple[ConditionResult, ...],
        *,
        cleanup_confirmed: bool,
    ) -> tuple[str, ...]:
        """Cooperative CPU/demo completion only; supervised attempts use reconcile."""
        errors = validate_group(self.protocol, binding, results)
        if not cleanup_confirmed:
            errors += ("cleanup_unconfirmed",)
        now = time.time()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._cooperative_only(binding)
            self._owned(binding)
            state = (
                ("fenced" if not cleanup_confirmed else "blocked")
                if errors
                else "accepted"
            )
            self.db.execute(
                "UPDATE attempts SET state=?,updated=?,results=? WHERE id=?",
                (
                    state,
                    now,
                    canonical_json([asdict(r) for r in results]),
                    binding.attempt_id,
                ),
            )
            if not errors:
                self.db.execute(
                    "INSERT INTO accepted VALUES(?,?,?)",
                    (binding.key.token, self.protocol.sha256, binding.attempt_id),
                )
            self._event(state, binding.attempt_id, {"errors": errors}, now)
        return errors

    def fail(
        self,
        binding: ExecutionBinding,
        failure: Failure,
        retry: RetryPolicy,
        *,
        cleanup_confirmed: bool,
        now: float | None = None,
        results: tuple[ConditionResult, ...] = (),
    ) -> str:
        """Cooperative CPU/demo failure only; supervised attempts use reconcile."""
        now = time.time() if now is None else now
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._cooperative_only(binding)
            self._owned(binding)
            count = self.db.execute(
                "SELECT count(*) FROM attempts WHERE group_key=?", (binding.key.token,)
            ).fetchone()[0]
            delay = retry.delay(failure, count, cleanup_confirmed=cleanup_confirmed)
            state = (
                "fenced"
                if not cleanup_confirmed
                else ("retryable" if delay is not None else "blocked")
            )
            if any(r.binding_sha256 != binding.sha256 for r in results):
                raise ValueError("foreign partial result")
            self.db.execute(
                "UPDATE attempts SET state=?,updated=?,retry_after=?,failure=?,results=? WHERE id=?",
                (
                    state,
                    now,
                    now + delay if delay is not None else None,
                    canonical_json(asdict(failure)),
                    canonical_json([asdict(r) for r in results]),
                    binding.attempt_id,
                ),
            )
            self._event(state, binding.attempt_id, asdict(failure), now)
        return state

    def authorize_retry(
        self,
        binding: ExecutionBinding,
        *,
        repair_sha256: str,
        cleanup_receipt_sha256: str,
        reason: str,
    ) -> None:
        """Explicit repair authorization, never an automatic validator bypass.

        The controller must verify cleanup against this attempt's ORIGINAL binding.
        Receipt hashes refer to durable external evidence, not elapsed time. Old
        partial results remain in their attempt and are not carried to the retry.
        """
        from robotactile.protocol import require_sha256

        require_sha256(repair_sha256)
        require_sha256(cleanup_receipt_sha256)
        if not reason.strip():
            raise ValueError("explicit repair reason required")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._cooperative_only(binding)
            row = self.db.execute(
                "SELECT * FROM attempts WHERE id=?", (binding.attempt_id,)
            ).fetchone()
            latest = self.db.execute(
                "SELECT id FROM attempts WHERE group_key=? ORDER BY rowid DESC LIMIT 1",
                (binding.key.token,),
            ).fetchone()
            if (
                not row
                or row["protocol"] != self.protocol.sha256
                or row["binding_hash"] != binding.sha256
                or not latest
                or latest[0] != binding.attempt_id
                or row["state"] not in ("blocked", "fenced")
            ):
                raise LeaseConflict(
                    "only the latest blocked/fenced attempt can be released"
                )
            self.db.execute(
                "UPDATE attempts SET state='retryable',retry_after=? WHERE id=?",
                (time.time(), binding.attempt_id),
            )
            self._event(
                "repair_authorized",
                binding.attempt_id,
                {
                    "repair_sha256": repair_sha256,
                    "cleanup_receipt_sha256": cleanup_receipt_sha256,
                    "original_binding_sha256": binding.sha256,
                    "reason": reason,
                },
                time.time(),
            )

    def record_progress(
        self, binding: ExecutionBinding, condition: str, stage: str
    ) -> None:
        if condition not in self.protocol.document["conditions"] or not stage:
            raise ValueError("invalid progress event")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._owned(binding)
            now = time.time()
            self.db.execute(
                "UPDATE attempts SET updated=? WHERE id=?", (now, binding.attempt_id)
            )
            self._event(
                "progress",
                binding.attempt_id,
                {"condition": condition, "stage": stage},
                now,
            )

    def events(
        self, after_sequence: int = 0, limit: int = 100
    ) -> list[dict[str, object]]:
        if after_sequence < 0 or not 1 <= limit <= 1000:
            raise ValueError("invalid event cursor/limit")
        rows = self.db.execute(
            "SELECT * FROM events WHERE protocol=? AND sequence>? ORDER BY sequence LIMIT ?",
            (self.protocol.sha256, after_sequence, limit),
        ).fetchall()
        return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]

    def recovery_binding(self, attempt_id: str) -> ExecutionBinding:
        row = self.db.execute(
            "SELECT binding FROM attempts WHERE id=? AND protocol=?",
            (attempt_id, self.protocol.sha256),
        ).fetchone()
        if not row:
            raise KeyError(attempt_id)
        raw = json.loads(row[0])
        raw["key"] = GroupKey(**raw["key"])
        return ExecutionBinding(**raw)

    def attempts(self) -> list[dict]:
        """Original identities, lifecycle and recorded failure; missing is not claimable."""
        rows = self.db.execute(
            "SELECT id,binding,state,retry_after,failure FROM attempts WHERE protocol=? ORDER BY rowid",
            (self.protocol.sha256,),
        ).fetchall()
        return [
            {
                **dict(row),
                "binding": ExecutionBinding.from_dict(json.loads(row["binding"])),
                "failure": json.loads(row["failure"]) if row["failure"] else None,
            }
            for row in rows
        ]

    def fence_stale(self, cutoff: float) -> int:
        """Do not kill or retry by elapsed time alone; preserve lane ownership."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            rows = self.db.execute(
                "SELECT id FROM attempts WHERE state='running' AND updated<? AND protocol=?",
                (cutoff, self.protocol.sha256),
            ).fetchall()
            for row in rows:
                self.db.execute(
                    "UPDATE attempts SET state='fenced' WHERE id=?", (row[0],)
                )
                self._event("fenced", row[0], {"reason": "heartbeat_lost"}, time.time())
        return len(rows)

    def missing(self) -> tuple[GroupKey, ...]:
        """Missing is not synonymous with claimable: blocked/running stay visible."""
        accepted = {
            r[0]
            for r in self.db.execute(
                "SELECT group_key FROM accepted WHERE protocol=?",
                (self.protocol.sha256,),
            )
        }
        return tuple(k for k in self.protocol.group_keys() if k.token not in accepted)

    def snapshot(
        self, *, now: float | None = None, stale_after_s: float = 60
    ) -> dict[str, object]:
        now = time.time() if now is None else now
        rows = self.db.execute(
            "SELECT group_key,state,updated FROM attempts WHERE protocol=? ORDER BY rowid",
            (self.protocol.sha256,),
        ).fetchall()
        latest = {r["group_key"]: dict(r) for r in rows}
        counts: dict[str, int] = {}
        for row in latest.values():
            counts[row["state"]] = counts.get(row["state"], 0) + 1
        doc = self.protocol.document
        sequence = self.db.execute(
            "SELECT coalesce(max(sequence),0) FROM events WHERE protocol=?",
            (self.protocol.sha256,),
        ).fetchone()[0]
        return {
            "protocol_sha256": self.protocol.sha256,
            "evidence_tier": doc["evidence_tier"],
            "generated_at_unix": now,
            "event_sequence": sequence,
            "target_groups": len(self.protocol.group_keys()),
            "accepted_groups": len(self.protocol.group_keys()) - len(self.missing()),
            "group_states": counts,
            "unstarted_groups": len(self.protocol.group_keys()) - len(latest),
            "stale_running": sum(
                r["state"] == "running" and now - r["updated"] > stale_after_s
                for r in latest.values()
            ),
            "gpu_inventory": {
                "status": "unavailable",
                "reason": "no_live_probe_attached",
            },
        }
