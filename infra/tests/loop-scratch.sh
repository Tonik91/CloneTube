# Sourced by the privileged, disposable media checks.
loop_backing() {
    local file=/sys/block/${loop##*/}/loop/backing_file
    if [[ -e $file ]]; then
        cat -- "$file"
    fi
}

scratch_allocation_unchanged() {
    local before=$1 after_container=$2 after_unmount=$3
    if [[ $before != "$after_container" || $before != "$after_unmount" ]]; then
        printf 'Backing size or allocation changed.\n' >&2
        return 1
    fi
}

scratch_create() {
    mkdir -- "$scratch"
    fallocate -l 2G -- "$backing"
    loop=$(losetup --find --show -- "$backing")
    mkfs.ext4 -q -m 0 -E nodiscard,lazy_itable_init=0 "$loop"
    mount -t ext4 -o nodev,nosuid,noexec,nodiscard "$loop" "$scratch"
    printf 'worker-1\n' >"$scratch/.clonetube-pair"
    chmod 0444 "$scratch/.clonetube-pair"
    chown 65532:65532 "$scratch"
    chmod 0700 "$scratch"
    sync -- "$backing"
}

scratch_release() {
    local alias fsroot mounts attempt active_backing
    if mountpoint -q "$scratch"; then
        umount -- "$scratch" || return
    fi
    if [[ -z $loop ]]; then
        return 0
    fi
    active_backing=$(loop_backing) || return
    if [[ -z $active_backing ]]; then
        loop=
        return 0
    fi
    if [[ $active_backing != "$backing" ]]; then
        printf 'Test loop no longer refers to %s\n' "$backing" >&2
        return 1
    fi
    # Docker Desktop can retain a host-side staging bind after container removal.
    mounts=$(findmnt -rn -S "$loop" -o TARGET,FSROOT || [[ $? == 1 ]]) || return
    while read -r alias fsroot; do
        [[ -n $alias ]] || continue
        if [[ $alias == /mnt/wsl/docker-desktop-bind-mounts/* && $fsroot == / ]]; then
            umount -- "$alias" || return
        else
            printf 'Test loop retains an unexpected mount at %s\n' "$alias" >&2
            return 1
        fi
    done <<<"$mounts"
    active_backing=$(loop_backing) || return
    if [[ $active_backing == "$backing" ]]; then
        losetup --detach "$loop" || return
    fi
    for (( attempt=0; attempt<50; attempt++ )); do
        active_backing=$(loop_backing) || return
        if [[ -z $active_backing ]]; then
            loop=
            return 0
        fi
        sleep 0.1
    done
    printf 'Test loop still in use: %s\n' "$loop" >&2
    return 1
}
