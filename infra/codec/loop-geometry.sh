# Read the kernel's loop geometry. Linux reports the size in 512-byte sectors.
verify_loop_geometry() {
    local device=$1 sys=${2:-/sys/block} sectors offset
    [[ $device =~ ^/dev/loop[0-9]+$ ]] || return 1
    IFS= read -r sectors <"$sys/${device##*/}/size" || return 1
    IFS= read -r offset <"$sys/${device##*/}/loop/offset" || return 1
    [[ $sectors == 4194304 && $offset == 0 ]]
}

refresh_desktop_scratch_bind() {
    local scratch=$1 hash mounts root target
    hash=$(printf '%s' "$scratch" | sha256sum) || return
    hash=${hash%% *}
    mounts=$(findmnt -rn -o FSROOT,TARGET) || return
    while read -r root target; do
        # A stale Desktop alias exposes the directory underneath the loop mount.
        [[ $root == "$scratch" &&
           $target =~ ^/mnt/wsl/docker-desktop-bind-mounts/[^/]+/$hash$ ]] || continue
        umount -- "$target" || return
        printf '%s\n' refreshed-desktop-scratch-bind
    done <<<"$mounts"
}
