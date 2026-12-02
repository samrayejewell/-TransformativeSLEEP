#!/usr/bin/env bash
set -euo pipefail
# Usage: bash production/render.sh approved-audio.wav background.jpg output.mp4 [seconds]
audio="${1:?Approved licensed audio required}"
image="${2:?Approved background required}"
output="${3:?Output path required}"
duration="${4:-43200}"
# Prepare a seamless cycle by crossfading the tail into the beginning.
length=$(ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 "$audio")
fade=5
end=$(awk -v n="$length" -v f="$fade" 'BEGIN {if(n<=2*f) exit 1; print n-f}')
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
ffmpeg -nostdin -v error -i "$audio" -filter_complex "[0:a]aresample=48000,asplit=3[h][m][t];[h]atrim=end=5,asetpts=PTS-STARTPTS[head];[m]atrim=start=5:end=$end,asetpts=PTS-STARTPTS[mid];[t]atrim=start=$end,asetpts=PTS-STARTPTS[tail];[tail][head]acrossfade=d=5[seam];[mid][seam]concat=n=2:v=0:a=1[out]" -map '[out]' -c:a pcm_s16le "$tmp/loop.wav"
ffmpeg -nostdin -v error -loop 1 -framerate 24 -i "$image" -stream_loop -1 -i "$tmp/loop.wav" -t "$duration" -vf "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,format=yuv420p" -c:v libx264 -preset ultrafast -tune stillimage -crf 24 -c:a aac -b:a 160k -movflags +faststart "$output"
