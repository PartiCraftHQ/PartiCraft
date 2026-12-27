"""Inert PE headers for filesystem-only CUDA discovery tests."""
import struct


def dll_image():
    image = bytearray(512)
    image[:2] = b'MZ'
    struct.pack_into('<I', image, 60, 128)
    struct.pack_into('<4sHH12xHHH', image, 128, b'PE\0\0', 0x8664, 1, 240, 0x2022, 0x20B)
    return bytes(image)
