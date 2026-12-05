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

sample() {
  local mem_total mem_avail swap_total swap_free disk_avail disk_pct load top
  mem_total=$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo)
  mem_avail=$(awk '/^MemAvailable:/ {print int($2/1024)}' /proc/meminfo)
  swap_total=$(awk '/^SwapTotal:/ {print int($2/1024)}' /proc/meminfo)
  swap_free=$(awk '/^SwapFree:/ {print int($2/1024)}' /proc/meminfo)
  read -r disk_avail disk_pct < <(df -Pm "${GITHUB_WORKSPACE:-$PWD}" | awk 'NR==2 {gsub("%","",$5); print $4, $5}')
  load=$(cut -d' ' -f1 /proc/loadavg)
  top=$(ps -eo rss=,comm= --sort=-rss | head -1 | awk '{printf "%s:%d", $2, $1/1024}')
  printf '%s,%s,%s,%s,%s,%s,%s,%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    "$((mem_total - mem_avail))" "$mem_avail" "$((swap_total - swap_free))" \
    "$disk_avail" "$disk_pct" "$load" "$top"
}

case "${1:-}" in
  start)
    interval="${3:-10}"
    echo "utc,mem_used_mib,mem_avail_mib,swap_used_mib,disk_avail_mib,disk_used_pct,load1,top_rss_proc_mib" > "$csv"
    nohup bash -c "while true; do \"$0\" sample \"$dir\" >> \"$csv\"; sleep $interval; done" \
      > /dev/null 2>&1 &
    echo $! > "$dir/sampler.pid"
    echo "resource monitor started (pid $(cat "$dir/sampler.pid"), every ${interval}s) -> $csv"
    ;;
  sample)
    sample
    ;;
  report)
    if [ -f "$dir/sampler.pid" ]; then kill "$(cat "$dir/sampler.pid")" 2> /dev/null || true; fi
    sample >> "$csv" 2> /dev/null || true
    (sudo -n dmesg 2> /dev/null || dmesg 2> /dev/null || true) \
      | grep -iE "out of memory|oom-kill|killed process" > "$dir/oom.txt" || true
    awk -F, 'NR>1 {
        n++
        if ($2 + 0 > mu + 0) mu = $2
        if (ma == "" || $3 + 0 < ma + 0) ma = $3
        if ($4 + 0 > su + 0) su = $4
        if (da == "" || $5 + 0 < da + 0) da = $5
        if (ld == "" || $7 + 0 > ld + 0) ld = $7
      }
      END {
        printf "samples=%d peak_mem_used_mib=%d min_mem_avail_mib=%d peak_swap_used_mib=%d min_disk_avail_mib=%d peak_load1=%s\n", n, mu, ma, su, da, ld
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
