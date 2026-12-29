
export_urma_device() {
    local devices candidates selected pattern eid_index
    case "${urma_dev:-bond}" in
        bond) pattern='^bonding_dev_[0-9]+$' ;;
        raw) pattern='^udma[A-Za-z0-9_.-]+$' ;;
        *) echo "[ERROR] urma_dev must be bond or raw" >&2; return 1 ;;
    esac
    command -v urma_admin >/dev/null 2>&1 || {
        echo "[ERROR] urma_admin command not found" >&2
        return 1
    }
    devices="$(urma_admin show --all 2>/dev/null)" || devices=""
    if ! awk -v pattern="$pattern" 'NF == 6 && $2 ~ pattern && $4 ~ /^eid[0-9]+$/ && $5 ~ /:/ && $6 == "ACTIVE" {found=1} END {exit !found}' <<< "$devices"; then
        devices+=$'\n'"$(urma_admin show --brief)" || return 1
    fi
    # Only accept devices that are both ACTIVE and carry a valid EID.
    # Full row (6 fields):  0  bonding_dev_1  UB  eid0 4245:...:0f00:0000  ACTIVE
    # Empty-EID row (4 fields):  1  bonding_dev_5  UB  ACTIVE
    # Empty-EID devices are reported ACTIVE but cannot build a URMA context,
    # so they must not be selected even if they sort first.
    candidates="$(awk -v pattern="$pattern" '
        NF == 6 && $1 ~ /^[0-9]+$/ && $2 ~ pattern && $4 ~ /^eid[0-9]+$/ &&
        $6 == "ACTIVE" && $5 ~ /:/ {print $2, substr($4, 4) + 0}' \
        <<< "$devices" | sort -k1,1V -k2,2n -u)" || return 1
    if [[ -z "$candidates" ]]; then
        # Fallback diagnostics: show what was seen so the failure is debuggable.
        local raw_count active_no_eid down_count
        raw_count=$(awk -v pattern="$pattern" '$1 ~ /^[0-9]+$/ && $2 ~ pattern' <<< "$devices" | wc -l)
        active_no_eid=$(awk -v pattern="$pattern" \
            'NF == 4 && $1 ~ /^[0-9]+$/ && $2 ~ pattern && $4 == "ACTIVE"' <<< "$devices" | wc -l)
        down_count=$(awk -v pattern="$pattern" \
            '$1 ~ /^[0-9]+$/ && $2 ~ pattern && $NF == "DOWN"' <<< "$devices" | wc -l)
        echo "[ERROR] urma_admin returned ${raw_count} ${urma_dev:-bond} device(s) \
(${down_count} DOWN, ${active_no_eid} ACTIVE without EID); none selectable" >&2
        return 1
    fi
    selected="${URMA_DEVICE:-auto}"
    if [[ "$selected" == auto ]]; then
        selected="${candidates%% *}"
    elif ! awk -v device="$selected" '$1 == device {found=1} END {exit !found}' <<< "$candidates"; then
        echo "[ERROR] URMA_DEVICE=$selected is not a reported ${urma_dev:-bond} device" >&2
        return 1
    fi
    eid_index="$(awk -v device="$selected" '$1 == device {print $2; exit}' <<< "$candidates")"
    export URMA_DEVICE="$selected" MC_EID_INDEX="$eid_index"
    export MC_YLT_URMA_DEVICE="$selected" MC_YLT_URMA_EID_INDEX="$eid_index"
    echo "[INFO] urma_dev=${urma_dev:-bond}, URMA_DEVICE=$URMA_DEVICE, EID_INDEX=$MC_EID_INDEX (urma_admin)" >&2
}

# NoF transport settings share the selected device. Keep this in the original
# common script; master and target do not need a separate selector or Python.
export_nof_urma_env() {
    : "${URMA_DEVICE:?select an URMA device first}"
    : "${MC_EID_INDEX:?select an URMA EID first}"
    local enabled=off balance=0
    unset MC_URMA_SET_BONDING_MODE MC_URMA_BONDING_BALANCE MC_URMA_ACTIVE_PORT
    case "${urma_dev:-bond}" in
        bond) enabled=on; balance=1; export MC_URMA_SET_BONDING_MODE=on MC_UB_NUMA_NODES=0 ;;
        raw) unset MC_UB_NUMA_NODES ;;
        *) echo "[ERROR] urma_dev must be bond or raw" >&2; return 1 ;;
    esac
    export MC_YLT_URMA_DEVICE="$URMA_DEVICE" MC_YLT_URMA_EID_INDEX="$MC_EID_INDEX"
    export MC_URMA_BONDING_MULTIPATH_ENABLE="$enabled"
    export MC_UB_NUMA_AFFINITY_ENABLE="$enabled" MC_UB_ELECTRICAL_NETWORK_ENABLE=false
    export SPDK_URMA_DEV_NAME="$URMA_DEVICE" SPDK_URMA_EID_INDEX="$MC_EID_INDEX"
    export MC_URMA_TRANS_MODE=RM SPDK_URMA_TRANS_MODE=RM
    export URMA_RPC_DEVICE="$URMA_DEVICE" URMA_RPC_ENABLE=0 URMA_RPC_EID_INDEX="$MC_EID_INDEX"
    # Ali optical bonding selects BALANCE + IODIE in SPDK. Raw UDMA uses neither.
    export SPDK_URMA_BONDING_BALANCE="$balance" SPDK_URMA_BONDING_MULTIPATH_ENABLE="$balance"
    export SPDK_URMA_NUMA_AFFINITY_ENABLE="$balance" SPDK_URMA_ACTIVE_PORT=-1
    export SPDK_URMA_ELECTRICAL_NETWORK_ENABLE=false
}
