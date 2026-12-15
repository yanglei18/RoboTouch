"""Explicit two-slot memory admission, separate from physical GPU emptiness."""

GIB = 1024 ** 3
SLOT_RESERVATION_BYTES = 35 * GIB
GPU_RESERVE_BYTES = 4 * GIB


def evaluate_slot_budget(
    total_bytes: int, free_bytes: int, used_bytes: int
) -> dict:
    """Evaluate one fresh NVML memory snapshot without reserving or launching.

    Call under the shared physical-GPU lock immediately before admission.
    These budgets apply only to the explicitly enabled independent-slot path.
    Invalid or inconsistent snapshots fail closed rather than being rounded.
    """
    values = (total_bytes, free_bytes, used_bytes)
    if any(type(value) is not int or value < 0 for value in values):
        raise ValueError("GPU memory requires nonnegative integer byte counts")
    if total_bytes <= 0 or free_bytes + used_bytes != total_bytes:
        raise ValueError("GPU memory total/free/used are inconsistent")
    minimum_total = 2 * SLOT_RESERVATION_BYTES + GPU_RESERVE_BYTES
    minimum_free = SLOT_RESERVATION_BYTES + GPU_RESERVE_BYTES
    return {
        "admissible": total_bytes >= minimum_total and free_bytes >= minimum_free,
        "total_bytes": total_bytes,
        "free_bytes": free_bytes,
        "used_bytes": used_bytes,
        "slot_reservation_bytes": SLOT_RESERVATION_BYTES,
        "gpu_reserve_bytes": GPU_RESERVE_BYTES,
        "minimum_total_bytes": minimum_total,
        "minimum_free_bytes": minimum_free,
        "scope": "independent_slots_memory_v1",
    }
