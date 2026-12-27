# FFmpeg

The native result exporter executes the separate, unmodified FFmpeg and ffprobe programs.
The pinned Windows build, archive checksum, size, build provider and source links are in
`packaging/windows/media-runtime.lock.json`. The build provider is linked from the
[upstream FFmpeg download page](https://ffmpeg.org/download.html).

This Gyan essentials build is GPLv3. Its original LICENSE and README are retained beside
the executables in `runtime/media`, which is included as a separate packaged resource.
The build configuration and external-library versions can be inspected with
`ffmpeg -version`; the build provider's source and configuration links are at
<https://www.gyan.dev/ffmpeg/builds/>. No FFmpeg DLL is linked into Studio.

When distributing a product containing these binaries, include their licenses and the
corresponding complete source for the exact FFmpeg build and linked libraries as required
by those licenses.
