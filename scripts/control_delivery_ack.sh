#!/usr/bin/env bash
# Shared fail-closed parser for the current remote importer invocation.
# Callers own transport, cursor and receipt writes.

magicscore_verify_remote_ack() {
    local import_log="$1"
    local expected_ack="$2"
    local marker started mtime before after
    marker="$(grep -E '^CONTROL_REMOTE_LOG started=[0-9]+ mtime=[0-9]+ before=[0-9a-f]{64} after=[0-9a-f]{64}$' <<<"$import_log" || true)"
    started="$(sed -nE 's/^CONTROL_REMOTE_LOG started=([0-9]+) mtime=([0-9]+) before=([0-9a-f]{64}) after=([0-9a-f]{64})$/\1/p' <<<"$marker")"
    mtime="$(sed -nE 's/^CONTROL_REMOTE_LOG started=([0-9]+) mtime=([0-9]+) before=([0-9a-f]{64}) after=([0-9a-f]{64})$/\2/p' <<<"$marker")"
    before="$(sed -nE 's/^CONTROL_REMOTE_LOG started=([0-9]+) mtime=([0-9]+) before=([0-9a-f]{64}) after=([0-9a-f]{64})$/\3/p' <<<"$marker")"
    after="$(sed -nE 's/^CONTROL_REMOTE_LOG started=([0-9]+) mtime=([0-9]+) before=([0-9a-f]{64}) after=([0-9a-f]{64})$/\4/p' <<<"$marker")"
    [[ "$started" =~ ^[0-9]+$ && "$mtime" =~ ^[0-9]+$ ]] || return 1
    [[ "$mtime" -ge "$started" ]] || return 1
    [[ "$before" != "$after" ]] || return 1
    grep -Fxq "$expected_ack" <<<"$import_log"
}
