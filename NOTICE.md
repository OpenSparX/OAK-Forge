# Source and design provenance

The job runtime was extracted and generalized from OpenSparX's C2 experiment
implementation. Original file hashes and packaging changes are recorded in
`evidence/provenance.json`. The framework product branch excludes model-specific implementations and assets.

Design research considered [ForgeKernel](https://github.com/OpenBMB/ForgeKernel)
and [DeepSeek's Super-Agent prototype](https://github.com/deepseek-ai/dsh-superagent-prototype).
Those projects are conceptual references, not dependencies or redistributed
source. OAK-Forge is not an official release of either project and makes no
endorsement claim. Third-party models and SDKs retain their own terms.

The v0.3 domain Skills distill locally accumulated inference engineering methods. Reviewed source names/hashes are recorded in `evidence/domain-skill-provenance.json`; complete private Skills and model-specific recipes are not redistributed.
