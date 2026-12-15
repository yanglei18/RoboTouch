"""Tiny CUDA Driver API check; call only inside a bounded, isolated probe.

No Torch/model dependency or GPU reset. Success checks UUID, allocation, device
write/readback and synchronization now; it cannot guarantee future reliability.
"""

from __future__ import annotations

import ctypes as c
import uuid
from contextlib import contextmanager
from typing import Iterator


@contextmanager
def verified_context(gpu_uuid: str, pci_bus_id: str | bytes) -> Iterator[None]:
    """Own an exercised context/allocation until scope exit (or process death)."""
    cuda = c.CDLL("libcuda.so.1")

    def call(name: str, argument_types: list, *arguments) -> None:
        function = getattr(cuda, name)
        function.argtypes, function.restype = argument_types, c.c_int
        code = function(*arguments)
        if code:
            raise RuntimeError(f"CUDA health {name} failed with code {code}")

    call("cuInit", [c.c_uint], 0)
    device = c.c_int()
    bus = pci_bus_id.encode() if isinstance(pci_bus_id, str) else pci_bus_id
    call(
        "cuDeviceGetByPCIBusId", [c.POINTER(c.c_int), c.c_char_p], c.byref(device), bus
    )
    identity = (c.c_ubyte * 16)()
    call("cuDeviceGetUuid", [c.c_void_p, c.c_int], c.byref(identity), device)
    if "GPU-" + str(uuid.UUID(bytes=bytes(identity))) != gpu_uuid:
        raise RuntimeError("CUDA health device UUID mismatch")
    context = c.c_void_p()
    call(
        "cuCtxCreate_v2",
        [c.POINTER(c.c_void_p), c.c_uint, c.c_int],
        c.byref(context),
        0,
        device,
    )
    memory = c.c_uint64()
    try:
        call("cuMemAlloc_v2", [c.POINTER(c.c_uint64), c.c_size_t], c.byref(memory), 16)
        try:
            call("cuMemsetD8_v2", [c.c_uint64, c.c_ubyte, c.c_size_t], memory, 0xA5, 16)
            buffer = (c.c_ubyte * 16)()
            call(
                "cuMemcpyDtoH_v2",
                [c.c_void_p, c.c_uint64, c.c_size_t],
                buffer,
                memory,
                16,
            )
            call("cuCtxSynchronize", [])
            if bytes(buffer) != bytes([0xA5]) * 16:
                raise RuntimeError("CUDA health readback mismatch")
            yield
        finally:
            call("cuMemFree_v2", [c.c_uint64], memory)
    finally:
        call("cuCtxDestroy_v2", [c.c_void_p], context)


def check(gpu_uuid: str, pci_bus_id: str | bytes) -> None:
    with verified_context(gpu_uuid, pci_bus_id):
        pass
