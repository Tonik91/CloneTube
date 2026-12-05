#!/usr/bin/env bash
set -euo pipefail
umask 077
source "$(dirname -- "${BASH_SOURCE[0]}")/loop-geometry.sh"

die() { printf 'Desktop scratch: %s\n' "$*" >&2; exit 1; }
(( EUID == 0 )) || die 'Requires sudo'
[[ ${2:-} =~ ^[a-f0-9]{64}$ ]] || die 'Expected an installation state hash'
action=${1:-}
installation_state=
case $action in
    up|down) [[ $# == 2 ]] || die 'Expected up/down and an installation state hash' ;;
    purge-preview)
        [[ $# == 3 && $3 == /* && $3 == "$(realpath -m -- "$3")" ]] || die 'Expected the canonical preview state path'
        installation_state=$3
        [[ ${installation_state##*/} == youtube-clone-preview ||
           ${installation_state##*/} == youtube-clone-preview-lifecycle-qa ]] || die 'Invalid preview state directory name'
        installation_hash=$(printf '%s' "$installation_state" | sha256sum)
        [[ ${installation_hash%% *} == "$2" ]] || die 'Preview state hash does not match the scratch pair'
        ;;
    *) die 'Expected up, down or purge-preview' ;;
esac
base=/var/lib/youtube-clone-desktop-codec
pair=$base/$2
backing=$pair/scratch.ext4
scratch=$pair/scratch
ipc=$pair/ipc
loop=
source "$(dirname -- "${BASH_SOURCE[0]}")/../tests/loop-scratch.sh"

private_directory() {
    [[ -d $1 && ! -L $1 && $(stat -c '%u:%g %a' -- "$1") == "$2 700" ]] ||
        die "Unexpected directory owner or mode: $1"
}

release_state_binds() {
    [[ -n $installation_state && -d $installation_state ]] || return 0
    local entry listing
    listing=$(mktemp)
    if ! find -P "$installation_state" -xdev -print0 >"$listing"; then
        rm -f -- "$listing"
        return 1
    fi
    while IFS= read -r -d '' entry; do
        if ! refresh_desktop_scratch_bind "$entry" >/dev/null; then
            rm -f -- "$listing"
            return 1
        fi
    done < "$listing"
    rm -f -- "$listing"
}

if [[ ! -e $base && ! -L $base ]]; then
    if [[ $action != up ]]; then release_state_binds; exit; fi
    mkdir -p -m 0700 -- "$base"
fi
private_directory "$base" 0:0
# Keep the enclosing root-owned directory locked when removing a scratch pair.
exec {base_fd}<"$base"
flock -x "$base_fd"
if [[ ! -e $pair && ! -L $pair ]]; then
    if [[ $action != up ]]; then release_state_binds; exit; fi
    mkdir -m 0700 -- "$pair"
fi
private_directory "$pair" 0:0
[[ ! -L $pair/lock && ( ! -e $pair/lock ||
    ( -f $pair/lock && $(stat -c '%u:%g %a %h' -- "$pair/lock") == '0:0 600 1' ) ) ]] ||
    die 'Invalid pair lock'
exec {pair_fd}>>"$pair/lock"
flock -x "$pair_fd"

verify_backing() {
    [[ -f $backing && ! -L $backing &&
        $(stat -c '%u:%g %a %h %s' -- "$backing") == '0:0 600 1 2147483648' ]] ||
        die 'Invalid backing file identity, permissions or size'
    (( $(stat -c '%b' -- "$backing") * 512 >= 2147483648 )) ||
        die 'Backing file is not fully allocated'
    [[ $(blkid -p -s TYPE -o value -- "$backing") == ext4 ]] || die 'Expected ext4 backing file'
}

verify_loop() {
    [[ $loop =~ ^/dev/loop[0-9]+$ && $(loop_backing) == "$backing" ]] ||
        die 'Unexpected loop backing file'
    verify_loop_geometry "$loop" ||
        die 'Unexpected loop size or offset'
}

verify_mount() {
    local mounted filesystem root flags fs_flags flag
    read -r mounted filesystem root flags fs_flags < <(
        findmnt -rn -M "$scratch" -o SOURCE,FSTYPE,FSROOT,VFS-OPTIONS,FS-OPTIONS
    ) || die 'Scratch is not a separate mount'
    [[ $mounted == "$loop" && $filesystem == ext4 && $root == / ]] ||
        die 'Scratch mount belongs to another backing device'
    [[ ,$fs_flags, != *,discard,* ]] || die 'Scratch must not discard backing blocks'
    for flag in rw nodev nosuid noexec; do
        [[ ,$flags, == *,"$flag",* ]] || die "Missing scratch mount option: $flag"
    done
    private_directory "$scratch" 65532:65532
    local marker=$scratch/.clonetube-pair
    [[ -f $marker && ! -L $marker &&
        $(stat -c '%u:%g %a %h' -- "$marker") == '0:0 444 1' &&
        $(<"$marker") == worker-1 ]] || die 'Invalid pair marker'
}

remove_pair() {
    if [[ -e $scratch ]]; then
        private_directory "$scratch" 0:0
        rmdir -- "$scratch"
    fi
    refresh_desktop_scratch_bind "$scratch" >/dev/null || die 'Cannot release the preview scratch bind'
    refresh_desktop_scratch_bind "$ipc" >/dev/null || die 'Cannot release the preview IPC bind'
    release_state_binds || die 'Cannot release preview state binds'
    if [[ -e $ipc ]]; then
        if mountpoint -q -- "$ipc"; then die 'Unexpected IPC mount'; fi
        rm -rf --one-file-system -- "$ipc"
    fi
    rm -f -- "$backing" "$pair/lock"
    rmdir -- "$pair"
}

[[ ! -L $scratch && ! -L $ipc ]] || die 'Scratch and IPC may not be symlinks'
if [[ -e $ipc ]]; then private_directory "$ipc" 65532:65532; fi
if [[ ! -e $backing && ! -L $backing ]]; then
    if [[ $action == purge-preview ]]; then
        if mountpoint -q -- "$scratch"; then die 'Backing file missing for an active mount'; fi
        remove_pair
        exit
    fi
    [[ ! -e $scratch ]] || die 'Backing file missing for existing scratch path'
    if [[ $action != up ]]; then exit 0; fi
    scratch_create
fi
if [[ $action == purge-preview ]] && ! mountpoint -q -- "$scratch"; then
    # Provisioning can have stopped before formatting. The root-owned,
    # non-linked file in this pair can still be removed after checking loops.
    [[ -f $backing && ! -L $backing && $(stat -c '%u:%g %a %h' -- "$backing") == '0:0 600 1' ]] ||
        die 'Invalid backing file identity or permissions'
else
    verify_backing
fi
loop=$(losetup -j "$backing" -n -O NAME)
if [[ -n $loop ]]; then verify_loop; fi

if mountpoint -q "$scratch"; then
    [[ -n $loop ]] || die 'Scratch mount has no matching loop device'
    verify_mount
elif [[ $action == up ]]; then
    if [[ ! -e $scratch ]]; then mkdir -m 0700 -- "$scratch"; fi
    private_directory "$scratch" 0:0
    [[ -z $(find "$scratch" -mindepth 1 -maxdepth 1 -print -quit) ]] ||
        die 'Unmounted scratch is not empty'
    if [[ -z $loop ]]; then
        loop=$(losetup --find --nooverlap --show -- "$backing")
        verify_loop
    fi
    mount -t ext4 -o nodev,nosuid,noexec,nodiscard "$loop" "$scratch"
    verify_mount
fi

if [[ $action != up ]]; then
    if [[ $action == purge-preview ]]; then
        if ! scratch_release; then
            [[ -n $loop && $(loop_backing) == "$backing" &&
               $(<"/sys/block/${loop##*/}/loop/autoclear") == 1 ]] || die 'Cannot release the preview loop'
            release_preview_polkit_mount || die 'Cannot release the retained preview scratch mount'
            scratch_release
        fi
        remove_pair
    else
        scratch_release
    fi
    exit
fi
if [[ ! -e $ipc ]]; then install -d -m 0700 -o 65532 -g 65532 -- "$ipc"; fi
private_directory "$ipc" 65532:65532

refresh_desktop_scratch_bind "$scratch" || die 'Cannot refresh the Docker Desktop scratch bind'
