"""Deprecated no-op: bundled offline Whisper dictation weights have been removed."""


def prepare() -> None:
    print('Offline Whisper dictation model has been removed; online dictation providers require no local weights.')


if __name__ == '__main__':
    prepare()
