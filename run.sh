#!/bin/zsh
# Jalankan Notula (menu-bar meeting recorder)
set -e
cd "$(dirname "$0")"
# Helper perekam audio sistem dikompilasi sekali, saat pertama dijalankan
if [[ ! -x helpers/audiocap || helpers/audiocap.swift -nt helpers/audiocap ]]; then
  swiftc -O helpers/audiocap.swift -o helpers/audiocap
fi
exec uv run notula
