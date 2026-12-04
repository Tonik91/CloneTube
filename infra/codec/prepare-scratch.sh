#!/usr/bin/env bash
# Host-side provisioning. Never format a backing file that already exists.
set -euo pipefail
umask 077
source "$(dirname -- "${BASH_SOURCE[0]}")/loop-geometry.sh"

die() {
    printf 'Codec scratch: %s\n' "$*" >&2
    exit 1
}

(( EUID == 0 )) || die 'Host provisioning requires root'
[[ $# == 1 && $1 =~ ^[a-f0-9]{64}$ ]] || die 'Expected the installation-state SHA-256'
[[ $(uname -m) == x86_64 && -f /sys/fs/cgroup/cgroup.controllers ]] ||
    die 'Native Linux amd64 and cgroup v2 are required'
[[ -d /run/systemd/system ]] &&
    [[ $(systemctl show docker.service --property LoadState --value) == loaded ]] ||
    die 'A native, systemd-managed Docker Engine is required for persistent loop mounts'
[[ -c /dev/loop-control ]] || die '/dev/loop-control is unavailable on this host'

state_id=$1
base=/var/lib/youtube-clone-codec
pair=$base/$state_id
image=$pair/scratch.ext4
scratch=$pair/scratch
ipc=$pair/ipc
budget=2147483648

root_dir() {
    local path=$1 mode=$2
    if [[ ! -e $path && ! -L $path ]]; then
        mkdir -m "$mode" -- "$path"
    fi
    [[ -d $path && ! -L $path && $(stat -c '%u:%g %a' -- "$path") == "0:0 $mode" ]] ||
        die "Unexpected directory ownership or permissions: $path"
}

root_dir "$base" 700
root_dir "$pair" 700
exec {codec_lock}>"$pair/provision.lock"
flock -x "$codec_lock"

# When mounted, this is the ext4 root and must have the pair's UID.
if ! mountpoint -q -- "$scratch"; then
    root_dir "$scratch" 700
    [[ -z $(find "$scratch" -mindepth 1 -maxdepth 1 -print -quit) ]] ||
        die 'The unmounted scratch directory must be empty'
fi

pending=
trap 'if [[ -n $pending ]]; then rm -f -- "$pending"; fi' EXIT

if [[ ! -e $image && ! -L $image ]]; then
    ! mountpoint -q -- "$scratch" || die 'Backing file is missing for an existing mount'
    available=$(stat -f -c '%a %S' -- "$pair")
    read -r blocks block_size <<<"$available"
    (( blocks * block_size >= budget )) || die 'At least 2 GiB of free backing storage is required'
    pending=$(mktemp -- "$pair/.scratch.XXXXXXXX")
    fallocate -l "$budget" -- "$pending"
    mkfs.ext4 -F -m 0 -E nodiscard,lazy_itable_init=0 -- "$pending" >/dev/null
    sync -d "$pending"
    ln -T -- "$pending" "$image"
    rm -- "$pending"
    pending=
    sync -f "$pair"
fi

[[ -f $image && ! -L $image && $(stat -c '%u:%g %a %h %s' -- "$image") == "0:0 600 1 $budget" ]] ||
    die 'Existing backing file has unexpected type, size or permissions'
(( $(stat -c '%b' -- "$image") * 512 >= budget )) ||
    die 'Existing backing file is not fully allocated'
[[ $(blkid -p -s TYPE -o value -- "$image") == ext4 ]] ||
    die 'Existing backing file does not contain ext4'

persist() {
    local target=$1
    pending=$(mktemp -- "${target%/*}/.clonetube.XXXXXXXX")
    cat >"$pending"
    chmod 0644 "$pending"
    if [[ -e $target || -L $target ]]; then
        [[ -f $target && ! -L $target && $(stat -c '%u:%g %a' -- "$target") == '0:0 644' ]] &&
            cmp -s -- "$target" "$pending" || die "Unexpected existing systemd configuration: $target"
    else
        sync -d "$pending"
        ln -T -- "$pending" "$target"
    fi
    rm -- "$pending"
    pending=
}

verify_mount() {
    local source filesystem options fsroot target backing
    read -r source filesystem options fsroot target < <(
        findmnt --mountpoint "$scratch" --noheadings --raw --output SOURCE,FSTYPE,VFS-OPTIONS,FSROOT,TARGET
    ) || die 'Scratch is not a separate mount'
    [[ $target == "$scratch" && $source =~ ^/dev/loop[0-9]+$ && $filesystem == ext4 && $fsroot == / ]] ||
        die 'Expected a separate loop ext4 mount'
    for flag in rw nodev nosuid noexec; do
        [[ ,$options, == *,"$flag",* ]] || die "Missing scratch mount flag: $flag"
    done
    verify_loop_geometry "$source" || die 'Unexpected loop device size or offset'
    backing=$(losetup --list --noheadings --output BACK-FILE -- "$source")
    [[ $backing == "$image" ]] || die 'Loop device is attached to a different backing file'
}

if mountpoint -q -- "$scratch"; then
    verify_mount
fi

mount_unit=$(systemd-escape --path --suffix=mount "$scratch")
persist "/etc/systemd/system/$mount_unit" <<UNIT
[Unit]
Description=CloneTube codec scratch ($state_id)
Before=docker.service

[Mount]
What=$image
Where=$scratch
Type=ext4
Options=loop,nodev,nosuid,noexec,nodiscard

[Install]
WantedBy=local-fs.target
UNIT

docker_dropins=/etc/systemd/system/docker.service.d
if [[ ! -e $docker_dropins && ! -L $docker_dropins ]]; then
    install -d -m 0755 "$docker_dropins"
fi
[[ -d $docker_dropins && ! -L $docker_dropins && $(stat -c '%u:%g %a' -- "$docker_dropins") == '0:0 755' ]] ||
    die 'Invalid Docker systemd configuration directory'
persist "/etc/systemd/system/docker.service.d/clonetube-codec-$state_id.conf" <<UNIT
[Unit]
RequiresMountsFor=$scratch
UNIT
systemctl daemon-reload
systemctl start "$mount_unit"
verify_mount

marker=$scratch/.clonetube-pair
if [[ ! -e $marker && ! -L $marker ]]; then
    [[ $(stat -c '%u:%g' -- "$scratch") == '0:0' ]] || die 'Missing marker on a previously prepared scratch mount'
    chmod 0700 "$scratch"
    pending=$(mktemp -- "$scratch/.pair.XXXXXXXX")
    printf 'worker-1\n' >"$pending"
    chmod 0444 "$pending"
    sync -d "$pending"
    ln -T -- "$pending" "$marker"
    rm -- "$pending"
    pending=
    sync -f "$scratch"
fi
[[ -f $marker && ! -L $marker && $(stat -c '%u:%g %a %h' -- "$marker") == '0:0 444 1' && $(<"$marker") == worker-1 ]] ||
    die 'The mounted scratch does not belong to this codec pair'
if [[ $(stat -c '%u:%g %a' -- "$scratch") == '0:0 700' ]]; then
    chown 65532:65532 -- "$scratch"
    sync -f "$scratch"
fi
[[ $(stat -c '%u:%g %a' -- "$scratch") == '65532:65532 700' ]] ||
    die 'Invalid scratch root ownership or permissions'

if [[ ! -e $ipc && ! -L $ipc ]]; then
    install -d -m 0700 -o 65532 -g 65532 -- "$ipc"
fi
[[ -d $ipc && ! -L $ipc && $(stat -c '%u:%g %a' -- "$ipc") == '65532:65532 700' ]] ||
    die 'Invalid private IPC directory'
systemctl enable "$mount_unit"
