# Raw RGB optical response v2

Local engineering surrogate, not calibrated sensor physics or a deployed experiment.
Explicit entry: `examples/protocols/mechanism_driven_v5_response_v2.json`.
Only F3 and F6 select the new S5-only `optical_raw_response_v2` registry.
The v1 contract and historical registries retain their original semantics and hashes.
F2 `dead_core_raw_rest_v1`, F7 `baseline_fixed_plateau_v1`, F4 50–90%,
A2 85%, and the other conditions are unchanged.

## F3: scar_raw_rgb_v2

For normalized raw RGB X, unchanged spatial scar M and unchanged RGB delta d,
Y = quantize(clip(X + M d, 0, 1)). Every channel within the scar, including
marker cores and guards, receives the same optical artifact. Pixels where M=0
are copied exactly from X. The existing contact proxy, spatial calibration,
source clock, permanent core and dynamic boundary are unchanged; marker-free
shading remains a proxy for mask dynamics only. There is no final current-marker
restoration. This additive chromatic scar is a bounded engineering surrogate for
surface contamination or damage, not a claim of measured optical scattering.

## F6: memory_raw_rest_residual_v2

Let B be the immutable raw rest image for the same sensor side, and R_t=X_t-B.
For each existing fast/slow branch j, select the original loading or recovery
time constant by comparing ||R_t|| with ||H_(j,t-1)||, then compute
H_(j,t)=exp(-dt/tau_j) H_(j,t-1)+(1-exp(-dt/tau_j)) R_t.
Retain the original slow-history share s and history mix m:
H_t=(1-s)H_(fast,t)+s H_(slow,t),
Y_t=quantize(clip(B+(1-m)R_t+m H_t,0,1)).

The full raw residual includes changes at both old and current marker locations.
No current marker is restored after mixing. Raw pixels are directly observed,
so no missing shading is inferred under marker masks. Initial memories are zero
(rest equilibrium); available pre-window frames warm the same causal state.
The first step uses the existing sample period, duplicate timestamps add no new
memory, and each sensor side has independent state. A new delivery/session resets
memory. Outside the configured output window the delivered frame stays clean,
while the existing causal prewarming policy remains in effect. Loading and release
are RGB magnitude proxies, not measured deformation, force or material constants.

Tests independently reconstruct both output equations, move marker locations,
check scar exterior identity, release memory, prefix causality, side isolation,
reset, duplicate timestamps, roundtrips, and unchanged other conditions.
