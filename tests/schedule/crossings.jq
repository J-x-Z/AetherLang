group_by(.shape)[] | . as $rows |
($rows | map(select(.engine=="cpu")) | INDEX(.profile.qubits)) as $cpu |
$rows | map(select(.engine!="cpu")) | group_by(.engine)[] |
sort_by(.profile.qubits) | map(. + {wins:(.profile.p50_ns < $cpu[.profile.qubits|tostring].profile.p50_ns)}) |
. as $g | range(1;length) as $i |
select($g[$i].wins != $g[$i-1].wins) |
[$g[$i].shape,$g[$i].engine,$g[$i-1].profile.qubits,$g[$i].profile.qubits] | @tsv
