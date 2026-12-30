#!/system/bin/sh
# Runs on the phone as the adb shell user: keeps Bluetooth and Bluetooth tethering on until reboot.
D=/data/local/tmp; PIDF=$D/phonedock-keepalive.pid
running() { [ -f $PIDF ] && grep -q phonedock-keepalive /proc/$(cat $PIDF)/cmdline 2>/dev/null; }
case "$1" in
  start) running && { echo running; exit 0; }
         setsid nohup sh $D/phonedock-keepalive.sh loop >/dev/null 2>&1 </dev/null &
         sleep 1; running && echo running || { echo failed; exit 1; } ;;
  stop) running && kill $(cat $PIDF); rm -f $PIDF; echo stopped ;;
  status) running && echo running || echo stopped ;;
  loop) echo $$ > $PIDF
    while true; do
      if [ "$(settings get global bluetooth_on)" = 0 ]; then svc bluetooth enable; sleep 6; fi
      # mTetherOn is the real switch; the bt-pan interface only exists while a computer is connected
      if dumpsys bluetooth_manager 2>/dev/null | grep -q 'mTetherOn: false'; then
        CLASSPATH=$D/phonedock-tether.jar app_process / Tether start bluetooth >/dev/null 2>&1
      fi
      sleep 15
    done ;;
esac
