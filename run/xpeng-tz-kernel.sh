#!/bin/bash -eu
#
# xpeng-tz-kernel.sh - put the system timezone into the kernel's sys_tz.
#
# The vfat/exfat drivers convert on-disk timestamps using sys_tz, and sys_tz
# resets to UTC at every boot. With sys_tz on UTC, a clip the car stamped at
# 14:25 local reads as 14:25 UTC - eleven hours in the future here - and the
# settle test in xpeng-archive.sh rejects it forever. It fails silently: the
# lane logs "0 new, N not settled".
#
# timedatectl set-timezone is not a fix: it only pushes the new zone to the
# kernel when the zone actually changes, and once the root filesystem is
# read-only it cannot write /etc/localtime at all. So set sys_tz directly, from
# the offset the system timezone has right now (DST included).

python3 - <<'PY'
import ctypes, datetime

now = datetime.datetime.now().astimezone()
off = -int(now.utcoffset().total_seconds() // 60)

class TZ(ctypes.Structure):
    _fields_ = [("tz_minuteswest", ctypes.c_int), ("tz_dsttime", ctypes.c_int)]

libc = ctypes.CDLL("libc.so.6", use_errno=True)
if libc.settimeofday(None, ctypes.byref(TZ(off, 0))) != 0:
    raise SystemExit("xpeng-tz-kernel: settimeofday failed")
print("xpeng-tz-kernel: sys_tz -> %+d min (%s, %s)" % (off, now.tzname(), now.strftime("%Z")))
PY
