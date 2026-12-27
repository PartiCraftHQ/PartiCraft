"""Deprecated no-op: bundled FFmpeg/FFprobe binaries are no longer required."""


def prepare() -> None:
    print('Bundled FFmpeg/FFprobe runtime has been removed; online dictation uses native Web Audio WAV capture.')


if __name__ == '__main__':
    prepare()
