# Keep the machine and service profiles in the same volume as the browser.
# The gateway moves this volume with the channel on each replacement.
set -eu
for base in /usr/share/sangfor /home/sangfor; do
    source="$base/.aTrust"
    target="/root/.mvsplit$base"
    if [ ! -L "$source" ]; then
        mkdir -p "$(dirname "$target")"
        if [ ! -d "$target" ]; then
            cp -a "$source" "$target"
        fi
        mv "$source" "$base/.aTrust.image"
        ln -s "$target" "$source"
    fi
done
# Local IPC belongs to the current container, never to the saved profile.
run=/usr/share/sangfor/.aTrust/var/run
mkdir -p "$run"
chmod 777 "$run"
find "$run" -type s -delete
exec start.sh
