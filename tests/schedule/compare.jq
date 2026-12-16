# Distinguish policy regret (same timed measurements) from a repeat with
# the automatic policy, which also captures timing variance and startup.
def value: if .scope=="with_setup" then .cold_including_selection_ns
           elif .preference=="latency" then .profile.p95_ns else .profile.p50_ns end;
if (map(.program_sha256)|unique|length)!=1 then error("different circuits") else . end |
(map(select(.requested=="auto"))|first) as $a |
map(select(.requested!="auto")) as $fixed |
($fixed|min_by(value)) as $best |
($fixed|map(select(.selected=="cpu"))|first|value) as $cpu |
($fixed|map(select(.selected==$a.selected))|first|value) as $selected |
{ id:$id, shape:$shape, qubits:$q, program:$a.program_sha256,scope:$a.scope,goal:$a.preference,
  engine:$a.selected,best:$best.selected,reason:$a.reason,decision_ns:$a.decision_ns,probe_ns:$a.probe_ns,
  cache_ns:$a.cache_ns,identity_ns:$a.identity_ns,auto_ns:($a|value),cpu_ns:$cpu,best_ns:($best|value),
  selected_ns:$selected,policy_regret:($selected/($best|value)-1),observed_ratio:(($a|value)/($best|value)),
  cold_auto_ns:$a.cold_including_selection_ns,cold_cpu_ns:($fixed|map(select(.selected=="cpu"))|first|.cold_including_selection_ns)
}
