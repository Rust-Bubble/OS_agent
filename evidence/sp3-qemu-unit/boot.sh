set -eu
timeout 360 qemu-system-x86_64 -accel tcg,thread=multi -cpu max -smp 3 -m 2048 -display none -serial stdio -monitor none -no-reboot -nic none "${@:3}" -kernel "$1" -drive file=unit-v1/unit.img,snapshot=on,format=raw,if=virtio -append 'root=/dev/vda rw console=ttyS0 init=/init-sp3 loglevel=4 panic=1 psi=1' >"$2" 2>&1
