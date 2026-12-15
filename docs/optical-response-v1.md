# Optical response v1

[Response-v1](../examples/protocols/mechanism_driven_v5_response_v1.json) is a local variant of [v5](dynamic-noise-v5.md) using schema v7 and the same scheduling and delivery code. Only F2 and F7 select `optical_rest_failure_v1`. The other twelve manifests retain v5 behavior, including the clean frame at index 0, onset at index 1, F4 coverage of 50–90% and A2 source loss of 85%. Earlier registries retain their original behavior. This revision changes the mechanisms and exposure. It provides no deployment or closed-loop evidence.

## F2 · Spatial Sensitivity Attenuation

Let I denote current RGB and B the hash-bound raw rest RGB for that side. The core returns B byte for byte, including stationary texture and markers. The transition region attenuates the entire I − B residual using the v5 spatial weights and dynamic periphery. Pixels outside the support stay unchanged. No current marker or guard band bypasses the operator. Core gain is zero. The 0.005 gain applies to the periphery. F2 overlaps with F4 in the core but adds a graded, dynamic boundary.

## F7 · High-Load Saturation

For RGB in [0, 1], the fixed spatial plateau is `P = B + 0.15 * (1 - B)`. It is independent of the current color, direction and marker displacement. Let q be the norm of the marker-free optical residual. The knee and transition width are both 0.002.

- At q ≤ 0.002, preserve I.
- For 0.002 < q < 0.004, blend full RGB toward P with smoothstep.
- At q ≥ 0.004, return quantized P exactly, including marker locations.

Only contact frames in the enabled window qualify. The saturated region may move even though the plateau is fixed. Unreliable estimates cannot establish load. The zero-indentation calibration supplies B. The headroom, thresholds and transition are engineering assumptions without measured high-load calibration.

## Offline comparison criteria

Reconstruct the formulas independently of delivery. Check each side’s reference, F2 core and exterior, F7 continuity and independence from high-response color, marker handling, registry restrictions and manifest round trips.

Compare Clean and both versions of F2 and F7 using identical UniVTac/Taxim simulation recordings, rest, seed, 60 Hz source and adapter sampling. The longest available recording at the time was about 4.87 s. Preserve its length and cadence. Run the pretrained VAE on one device with independent streaming caches per condition and branch. Check input hashes, identical cold frames, finiteness and geometry. Report distances to Clean, version differences and residuals over time separately from task success. With `tactile_denoise=true`, observed global encodings and generated policy conditioning are distinct. Store outputs separately from historical artifacts.
