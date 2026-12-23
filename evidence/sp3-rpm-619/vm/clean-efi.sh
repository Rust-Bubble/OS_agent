set -euo pipefail
fw=firmware/efi/usr/share/OVMF
grub-mkstandalone -O x86_64-efi -o firmware/esp/EFI/BOOT/BOOTX64.EFI 'boot/grub/grub.cfg=grub.cfg'
cp "$fw/OVMF_VARS_4M.fd" firmware/vars.fd
timeout 390 qemu-system-x86_64 -accel tcg,thread=multi -cpu max -smp 3 -m 2048 -display none -serial stdio -monitor none -no-reboot -nic none \
 -drive if=pflash,format=raw,readonly=on,file="$fw/OVMF_CODE_4M.fd" -drive if=pflash,format=raw,file=firmware/vars.fd \
 -drive file=clean.img,format=raw,if=virtio -drive file=fat:rw:firmware/esp,format=raw,if=ide > clean-efi.log 2>&1
tail -12 clean-efi.log
