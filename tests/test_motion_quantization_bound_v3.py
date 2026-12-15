"""Bound a known stop/illumination quantization ambiguity, not perfect motion truth."""

import numpy as np
from test_physical_optical_v3 import v3_manifest

from robotactile.kernel.contracts import ContactPhase
from robotactile.kernel.optical.contact_dynamics import ContactDynamics


def test_stop_coincident_with_offset_has_no_sustained_history_borrowing():
    base = np.full((96, 96, 3), 0.4)
    supported = np.ones((96, 96), dtype=bool)
    y, x = np.indices(supported.shape)
    tracker, manifest = ContactDynamics(), v3_manifest()
    bends, reliable = [], []
    for i in range(66):
        shift = min(i, 40) * 0.04
        bump = 0.2 * np.exp(-((x - 40 - shift) ** 2 + (y - 45) ** 2) / 18)
        image = np.rint((base + bump[..., None] + max(i - 40, 0) * 0.001) * 255) / 255
        state, diag = tracker.update(
            manifest, "left", image, base, supported, ContactPhase.SUSTAINED, i * 0.025
        )
        bends.append(np.asarray(state["bend"]))
        reliable.append(diag["motion_reliable"])
    assert sum(reliable[:41]) > 20
    # One ambiguous first-stop sample is tolerated; continued steering is not.
    assert sum(reliable[41:]) <= 1
    assert not any(reliable[42:])
    assert np.linalg.norm(bends[41]) <= 0.075
    for i in range(42, len(bends)):
        np.testing.assert_allclose(
            bends[i], bends[41] * np.exp(-(i - 41) * 0.025 / 0.4), atol=1e-12
        )
