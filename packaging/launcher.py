"""ビルドしたアプリの入口（PyInstaller がこのファイルから組み立てる）。"""

import sys

from shin_tokumei.app import main

if __name__ == "__main__":
    sys.exit(main())
