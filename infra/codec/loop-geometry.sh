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

# Ubuntu's polkit may retain a read-only copy of this exact mount in its
# private mount namespace after the owning Docker containers are gone.
release_preview_polkit_mount() {
    local proc_root=${1:-/proc}
    local pid namespace_fd namespace mount source filesystem root options
    pid=$(systemctl show --property MainPID --value polkit.service 2>/dev/null) || return 0
    [[ $pid =~ ^[1-9][0-9]*$ ]] || return 0
    grep -Fxq '0::/system.slice/polkit.service' "$proc_root/$pid/cgroup" 2>/dev/null || return 0
    exec {namespace_fd}<"$proc_root/$pid/ns/mnt" || return 1
    namespace=/proc/$$/fd/$namespace_fd
    local result=0
    if mount=$(nsenter --mount="$namespace" -- findmnt -rn -M "$scratch" -o SOURCE,FSTYPE,FSROOT,VFS-OPTIONS); then
        read -r source filesystem root options <<<"$mount"
        if [[ $source == "$loop" && $filesystem == ext4 && $root == / &&
              ,$options, == *,ro,* && ,$options, == *,nodev,* &&
              ,$options, == *,nosuid,* && ,$options, == *,noexec,* &&
              $(loop_backing) == "$backing" ]]; then
            nsenter --mount="$namespace" -- umount -- "$scratch" || result=$?
        else
            result=1
        fi
    fi
    exec {namespace_fd}<&-
    return "$result"
}
