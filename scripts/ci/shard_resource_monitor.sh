#!/usr/bin/env bash
# Sample memory, swap, disk and load on a hosted test shard (#2183).
#
#   shard_resource_monitor.sh start  <dir> [interval-seconds]
#   shard_resource_monitor.sh report <dir>
#
# `start` launches a detached sampler that appends one CSV row per interval to
# <dir>/samples.csv. `report` stops it, prints peaks to the job log (plus a
# ::notice:: line), and appends any kernel OOM-killer lines to <dir>/oom.txt.
# It never fails the job: telemetry must not change the gate's outcome.
set -u

dir="${2:-resource-monitor}"
mkdir -p "$dir"
csv="$dir/samples.csv"
# Overridable so tests can emulate a host without /proc (macOS).
proc="${SHARD_MONITOR_PROC:-/proc}"

meminfo() {
  # MiB for one /proc/meminfo field, or NA where /proc is absent (macOS, #2185 D2185-01).
  if [ ! -r "$proc/meminfo" ]; then echo NA; return; fi
  awk -v key="$1:" '$1 == key {print int($2 / 1024); found = 1} END {if (!found) print "NA"}' \
    "$proc/meminfo"
}

diff_or_na() {
  if [ "$1" = NA ] || [ "$2" = NA ]; then echo NA; else echo $(($1 - $2)); fi
}

sample() {
  local mem_total mem_avail swap_total swap_free disk_avail disk_pct load top
  mem_total=$(meminfo MemTotal)
  mem_avail=$(meminfo MemAvailable)
  swap_total=$(meminfo SwapTotal)
  swap_free=$(meminfo SwapFree)
  read -r disk_avail disk_pct < <(df -Pm "${GITHUB_WORKSPACE:-$PWD}" 2> /dev/null \
    | awk 'NR==2 {gsub("%","",$5); print $4, $5}')
  load=$(cut -d' ' -f1 "$proc/loadavg" 2> /dev/null || true)
  top=$( (ps -eo rss=,comm= --sort=-rss 2> /dev/null || ps -axo rss=,comm= 2> /dev/null | sort -rn) \
    | head -1 | awk '{printf "%s:%d", $2, $1/1024}')
  printf '%s,%s,%s,%s,%s,%s,%s,%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    "$(diff_or_na "$mem_total" "$mem_avail")" "$mem_avail" \
    "$(diff_or_na "$swap_total" "$swap_free")" \
    "${disk_avail:-NA}" "${disk_pct:-NA}" "${load:-NA}" "${top:-NA}"
}

case "${1:-}" in
  start)
    interval="${3:-10}"
    echo "utc,mem_used_mib,mem_avail_mib,swap_used_mib,disk_avail_mib,disk_used_pct,load1,top_rss_proc_mib" > "$csv"
    # Detach without nohup: on a macOS host with no console nohup exits 127 and the
    # sampler never starts (#2185 review). Ignoring HUP in a subshell is portable.
    (
      trap '' HUP
      exec bash -c 'while true; do bash "$1" sample "$2" >> "$3"; sleep "$4"; done' _ "$0" "$dir" "$csv" "$interval"
    ) > /dev/null 2>&1 &
    pid=$!
    echo "$pid" > "$dir/sampler.pid"
    sleep 1
    if kill -0 "$pid" 2> /dev/null; then
      echo "resource monitor started (pid $pid, every ${interval}s) -> $csv"
    else
      echo "::warning title=Shard resources::resource monitor failed to start; no samples will be recorded"
    fi
    ;;
  sample)
    sample
    ;;
  report)
    if [ -f "$dir/sampler.pid" ]; then kill "$(cat "$dir/sampler.pid")" 2> /dev/null || true; fi
    sample >> "$csv" 2> /dev/null || true
    (sudo -n dmesg 2> /dev/null || dmesg 2> /dev/null || true) \
      | grep -iE "out of memory|oom-kill|killed process" > "$dir/oom.txt" || true
    # NA (unreadable) fields never count toward a peak or minimum (#2185 D2185-02).
    awk -F, '
      function num(v) { return v != "" && v != "NA" }
      function hi(cur, v) { return (num(v) && (cur == "NA" || v + 0 > cur + 0)) ? v : cur }
      function lo(cur, v) { return (num(v) && (cur == "NA" || v + 0 < cur + 0)) ? v : cur }
      BEGIN { mu = ma = su = da = ld = "NA" }
      NR > 1 { n++; mu = hi(mu, $2); ma = lo(ma, $3); su = hi(su, $4); da = lo(da, $5); ld = hi(ld, $7) }
      END {
        printf "samples=%d peak_mem_used_mib=%s min_mem_avail_mib=%s peak_swap_used_mib=%s min_disk_avail_mib=%s peak_load1=%s\n", n, mu, ma, su, da, ld
      }' "$csv" | tee "$dir/summary.txt"
    echo "::notice title=Shard resources::$(cat "$dir/summary.txt")"
    if [ -s "$dir/oom.txt" ]; then
      echo "::warning title=Kernel OOM killer::$(wc -l < "$dir/oom.txt") OOM line(s); see $dir/oom.txt"
      cat "$dir/oom.txt"
    fi
    ;;
  *)
    echo "usage: $0 start|report <dir> [interval-seconds]" >&2
    exit 2
    ;;
esac
exit 0
