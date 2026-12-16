# RoboTouch third-party notices

RoboTouch retains the RoboTactile attribution in [NOTICE](NOTICE) and the
existing [LICENSE](LICENSE). The source release includes adapters and model
identifiers. The [task bundle](docs/guides/assets.md#what-the-task-files-contain)
includes local protocol copies and simulated no-contact tactile references.
Obtain the external software, scene assets and checkpoints
separately. See [External assets](docs/guides/assets.md) for the archived
variants and the [missing materials](examples/reproduction/missing-materials.json)
for outstanding access and redistribution questions.

Before adding any external files to a distribution, identify their exact
revision, retain the original notices and review each component separately.
This includes Isaac Sim, Isaac Lab, cuRobo, robot and scene assets, datasets,
encoders and model weights. The FTP-1 metadata also points to
[Gemma terms](https://ai.google.dev/gemma/terms). The records establish no
redistribution permission for any of the four model checkpoints or their
task-specific variants. The Dream-Tac file-level issue is detailed below.

## Retained RoboTactile notice

The existing RoboTactile-owned Apache-2.0 notice is retained. This refactor does
not select a new license, relicense external model code, or redistribute weights.
The retained historical notices describe extraction of RoboTactile benchmark
kernel and adapter code. Historical source maps cover only part of the current
tree; their scope is documented below. Existing upstream notices/terms still apply
when external runtimes are installed separately.

For any proposed distribution of external components, review the original project's
`THIRD_PARTY_NOTICES.md` and the exact upstream revisions/artifacts. The historical notice records license
limitations/conflicts for some model runtimes and checkpoints. It is historical
provenance, not a newly verified legal assessment. No external source checkout,
Isaac runtime, cuRobo binary, model checkpoint, dataset or private deployment
configuration is included in this package.

## Self-contained provenance boundary

This checkout has no `migration/` directory. Six historical maps were located in
a preserved local backup; their hashes and comparison against the standalone Git
baseline are recorded in [provenance](docs/provenance/README.md). These maps record local
origins and transformations for an earlier tree, with explicit gaps for current
files. They do not establish copyright ownership or redistribution permission.
Their complete retained JSON records, including transformations and auxiliary
sources, are now included in [historical source records](docs/provenance/historical-source-records.json).
Historical validation statements remain historical; this import performs no new
upstream or licensing verification. The standalone commit chain is documented in
the provenance page.
The existing Apache-2.0 text in `LICENSE` and attribution in `NOTICE` are retained
unchanged in substance; this does not change external terms.

The dated statements and upstream links below are preserved historical records
from the baseline notice. They were not independently rechecked with upstream
in this preparation, and are not current legal conclusions or new permissions.

For maintainers reviewing optional runtime integrations, these are the exact
historical upstream source references recorded by the original project:

| External component (not bundled) | Historical source reference | Release boundary |
|---|---|---|
| UniVTAC / ACT | [05bcd3ed](https://github.com/univtac/UniVTAC/tree/05bcd3edb92237107efa40105292a24f1a9fd761) | Review root and nested ACT/DETR notices separately |
| N0-TWAM | [c43a2160](https://github.com/neoteai/N0-TWAM/tree/c43a2160dd31c449d92b28eab52c0e2f09e4738a) | Original inventory reports non-commercial/share-alike terms; no runtime or weight redistribution here |
| N0-VTLA | [03a0ce4d](https://github.com/neoteai/N0-VTLA/tree/03a0ce4d7091ca2354864796770715aa212601b7) | Original inventory reports share-alike source terms; weights have separate terms |
| Dream-Tac | [14bab51d](https://github.com/LYFCLOUDFAN/Dream-Tac/tree/14bab51d6862fd07124745c55cd395ea5caa9fd3) | Original inventory flags conflicting file-level notices; unresolved |
| FTP-1 | [89fa681d](https://github.com/michaelyuancb/ftp1-policy/tree/89fa681d6c014cce28300946b7526db808e0b1c1) | Source terms do not establish checkpoint redistribution rights |

The retained notice states that on 2026-09-28 the maintainer explicitly confirmed authority to distribute the
RoboTactile kernel/adapter source listed in the migration maps under Apache-2.0,
and confirmed it contains no unauthorized third-party code. This records the
maintainer's declaration, not an independent legal clearance or a license grant
for external runtimes, weights or datasets. Existing attribution is retained.

The retained notice records a Dream-Tac file-level check at the exact revision above:
[`cosmos_policy/config/experiment/cosmos_policy_experiment_configs.py`](https://raw.githubusercontent.com/LYFCLOUDFAN/Dream-Tac/14bab51d6862fd07124745c55cd395ea5caa9fd3/cosmos_policy/config/experiment/cosmos_policy_experiment_configs.py)
was reported to carry an NVIDIA proprietary/confidential header restricting distribution
without prior written consent. The original inventory's root-license claim does
not resolve that file-level concern. This file and upstream checkout are not
bundled; clarification from the relevant rights holders remains separate.

FTP-1 checkpoint terms at
`MJJJJ1064/ftp1_univtac_finetune@620ac69b4fffd2341300cfef1b1d224d56710ed3`
remain unverified; failed retrieval of its model card is not evidence of a missing
license. Source-code terms alone do not establish checkpoint distribution rights.
Other historical notices were not revalidated file by file in this CPU refactor.
No external runtime or weights are bundled. Tests and examples use generated arrays.

The retained notice also records retrieval on 2026-09-28 of exact-revision root license texts for
[UniVTAC](https://raw.githubusercontent.com/univtac/UniVTAC/05bcd3edb92237107efa40105292a24f1a9fd761/LICENSE)
and [FTP-1](https://raw.githubusercontent.com/michaelyuancb/ftp1-policy/89fa681d6c014cce28300946b7526db808e0b1c1/LICENSE)
(Apache-2.0), and
[N0-VTLA](https://raw.githubusercontent.com/neoteai/N0-VTLA/03a0ce4d7091ca2354864796770715aa212601b7/LICENSE)
(CC-BY-SA-4.0 for original material except separately noted files). These checks
confirm those root notices only, not every nested file or any model weights.
The N0-TWAM root `LICENSE` URL returned 404, and the FTP-1 model-card/API requests
were unavailable through the retrieval service; neither proves absent terms or
permission to redistribute. Their historical entries remain unverified here.

The source-only release procedure and authorization boundary are described in
[release scope](docs/operations/release.md). External-component checks apply when those
components are proposed for redistribution; they do not imply that this package
bundles them or that their terms have been cleared.
