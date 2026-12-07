#!/usr/bin/env bash
# PinhOS MODERN — Hardware Volume & Brightness Key Handler (scripts/pinhos_media_key.sh)
# Invoked by labwc keybinds (XF86Audio* / XF86MonBrightness*) so media keys work
# globally even inside fullscreen web apps (YouTube / Chromium).

set -euo pipefail
ACT="${1:-}"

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
    ;;
  vol_down)
    if command -v wpctl >/dev/null 2>&1; then
      wpctl set-volume @DEFAULT_AUDIO_SINK@ 5%- 2>/dev/null || true
    elif command -v pactl >/dev/null 2>&1; then
      pactl set-sink-volume @DEFAULT_SINK@ -5% 2>/dev/null || true
    elif command -v amixer >/dev/null 2>&1; then
      amixer sset Master 5%- 2>/dev/null || true
    fi
    ;;
  vol_mute)
    if command -v wpctl >/dev/null 2>&1; then
      wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle 2>/dev/null || true
    elif command -v pactl >/dev/null 2>&1; then
      pactl set-sink-mute @DEFAULT_SINK@ toggle 2>/dev/null || true
    elif command -v amixer >/dev/null 2>&1; then
      amixer sset Master toggle 2>/dev/null || true
    fi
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
    ;;
esac
