#!/usr/bin/env bash
# 停止并移除 vidparse 的 systemd 服务（保留项目文件与下载目录）。
# 用法：sudo bash deploy/linux/uninstall.sh
set -euo pipefail

SERVICE="vidparse"
UNIT="/etc/systemd/system/${SERVICE}.service"

if [ "$(id -u)" -ne 0 ]; then
  echo "需要 root：sudo bash deploy/linux/uninstall.sh" >&2
  exit 1
fi

systemctl stop "${SERVICE}" 2>/dev/null || true
systemctl disable "${SERVICE}" 2>/dev/null || true
rm -f "${UNIT}"
systemctl daemon-reload
systemctl reset-failed "${SERVICE}" 2>/dev/null || true
echo "已移除 ${SERVICE}。项目文件与下载目录未改动。"
