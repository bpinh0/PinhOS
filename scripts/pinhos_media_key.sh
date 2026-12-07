#!/usr/bin/env bash
# PinhOS MODERN — Hardware Volume, Brightness, Lock & Recovery Key Handler
# Invoked by labwc keybinds so media & system keys work globally even inside fullscreen apps.

set -euo pipefail
ACT="${1:-}"

notify_osd() {
  local kind="$1"
  [ -S /tmp/pinhos_osd.sock ] || return 0
  python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM); s.sendto(sys.argv[1].encode(),"/tmp/pinhos_osd.sock"); s.close()' "{\"kind\":\"${kind}\"}" >/dev/null 2>&1 || true
}

case "${ACT}" in
  vol_up)
    if command -v wpctl >/dev/null 2>&1; then
      wpctl set-mute @DEFAULT_AUDIO_SINK@ 0 2>/dev/null || true
      wpctl set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 5%+ 2>/dev/null || true
    elif command -v pactl >/dev/null 2>&1; then
      pactl set-sink-mute @DEFAULT_SINK@ 0 2>/dev/null || true
      pactl set-sink-volume @DEFAULT_SINK@ +5% 2>/dev/null || true
    elif command -v amixer >/dev/null 2>&1; then
      amixer sset Master 5%+ unmute 2>/dev/null || true
    fi
    notify_osd volume &
    ;;
  vol_down)
    if command -v wpctl >/dev/null 2>&1; then
      wpctl set-volume @DEFAULT_AUDIO_SINK@ 5%- 2>/dev/null || true
    elif command -v pactl >/dev/null 2>&1; then
      pactl set-sink-volume @DEFAULT_SINK@ -5% 2>/dev/null || true
    elif command -v amixer >/dev/null 2>&1; then
      amixer sset Master 5%- 2>/dev/null || true
    fi
    notify_osd volume &
    ;;
  vol_mute)
    if command -v wpctl >/dev/null 2>&1; then
      wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle 2>/dev/null || true
    elif command -v pactl >/dev/null 2>&1; then
      pactl set-sink-mute @DEFAULT_SINK@ toggle 2>/dev/null || true
    elif command -v amixer >/dev/null 2>&1; then
      amixer sset Master toggle 2>/dev/null || true
    fi
    notify_osd volume &
    ;;
  bl_up|bl_down)
    BL_DEV="$(ls -d /sys/class/backlight/* 2>/dev/null | head -n1 || true)"
    if [ -n "${BL_DEV}" ] && [ -w "${BL_DEV}/brightness" ]; then
      CUR="$(cat "${BL_DEV}/brightness")"
      MAX="$(cat "${BL_DEV}/max_brightness")"
      STEP=$(( MAX / 9 ))
      [ "${STEP}" -lt 1 ] && STEP=1
      if [ "${ACT}" = "bl_up" ]; then
        NXT=$(( CUR + STEP ))
        [ "${NXT}" -gt "${MAX}" ] && NXT="${MAX}"
      else
        NXT=$(( CUR - STEP ))
        [ "${NXT}" -lt 1 ] && NXT=1
      fi
      echo "${NXT}" > "${BL_DEV}/brightness"
    fi
    notify_osd brightness &
    ;;
  lock)
    notify_osd lock &
    ;;
  recover)
    systemctl restart pinhos-modern.service 2>/dev/null || sudo -n systemctl restart pinhos-modern.service 2>/dev/null || true
    ;;
esac
