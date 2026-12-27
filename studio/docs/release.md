# Windows 桌面构建

在 `studio/` 工作区目录按目标选择构建命令。

- `scripts/build-windows.ps1` 生成 `dist/PartiCraft-win32-x64` 桌面程序目录和安装包。
- `scripts/build-preprocessing.ps1 -SkipInstaller` 生成前处理程序目录。

使用 `scripts/package-portable.py --runtime-only` 打包便携版。通过 `--app` 指定程序目录，`--output` 指定输出目录，`--archive` 指定 ZIP 路径，`--version` 指定版本号。脚本生成 `RELEASE-MANIFEST.json` 并校验包内文件的 SHA-256 摘要。
