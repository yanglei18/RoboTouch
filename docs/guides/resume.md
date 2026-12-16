# Resume a local evaluation

To resume a run, you need the original output directory and the same
run ID you supplied at launch. If you used the CLI, [follow these steps](README.md#stop-and-continue).
If you only want to read finished results, [open the saved report](results.md).

## Python checkpoints

Start with a fresh directory on a local POSIX filesystem. Pass a stable
`run_id` **on the first call**. Set `resume=True` only when continuing
that interrupted run.

```python
from robotouch import evaluate_all

def show(event):
    print(f"{event['completed']}/{event['total']} "
          f"{event['task']} seed={event['seed']} "
          f"{event['condition']} {event['status']}", flush=True)

# Supply your own tasks and a digest of your pinned inputs.
def run(tasks, revision_digest, *, resume=False):
    return evaluate_all(tasks, output_dir="../my-run", run_id=revision_digest,
                        resume=resume, progress=show)
```

Use a digest of your adapter and validator code, model weights, configuration,
simulator build, assets and environment as the ID. Pin these for **all** tasks.
The SDK cannot detect external changes hidden behind the same identifiers.
Use a new directory and ID if anything changes. The ID appears in the files,
so keep secrets out of it.

Each line after the header in `progress.jsonl` records a row, its policy
metadata and a chained checksum. The SDK flushes and syncs each record
before calling `progress`, including skipped conditions. The count includes
restored rows. Only new rows trigger callbacks. You can use the callback
without a run ID for progress alone. Without an ID the original one-shot
behavior applies, including partial exports on a handled interruption.

After Ctrl-C or process loss, ensure the previous process has stopped.
Run the same code with `resume=True`. The SDK locks the file, checks its
integrity, package source and version, contract, plans and row order,
and restores the Clean reset hash for a partially completed seed. Each
new episode checks the policy identity and any available backend and success
predicate IDs before reset. Completed tasks do not reload adapters.
An episode interrupted before writing a row starts from the beginning.
Recorded rows stay in place, including failures. Execution or cleanup errors
stop the run and produce partial reports. Incomplete pairs cannot score.

Resume requires a directory containing only the intact `progress.jsonl`.
An unfinished run keeps that file until the normal report export, which
also retains it. If a write tore, a report already exists, or the inputs
differ, preserve the directory and start separately. Never edit the file
to drop failed rows. Checksums detect accidental damage, and you should
only resume your own trusted runs. These local files cannot resume a
campaign or establish formal acceptance.
