# Two-sided Wilson interval. Only the simulated IID rows support binomial inference.
def wilson($k;$n):
  1.959963984540054 as $z | ($k/$n) as $p | ($z*$z/$n) as $a |
  ($z * (($p*(1-$p)+$a/4)/$n|sqrt)) as $h |
  [(if $k==0 then 0 else ($p+$a/2-$h)/(1+$a) end),
   (if $k==$n then 1 else ($p+$a/2+$h)/(1+$a) end)];
def gate($test;$msg): if $test then . else error($msg) end;
def measured($n;$found): {n:$n,recognized:$found,wrong_id:0,rejected:($n-$found)};
def external:
  if .embedded==null then {status:"unverified",reason:"FV_TREE not supplied. Use build.json and fit.ll as independent inputs."}
  else
  .["cpu-copies"].summary as $cpu | .embedded.summary as $app |
  .mutations.canonical_pair_sort as $canonical | .controls.uniform as $uniform |
  (.controls.models.hadamard.rates[]|select(.flip_p==0.1)) as $noise |
  (.["native-matched"]+.["native-grover"]) as $native |
  [.binding.cases[]|select(.integrity=="invalid")] as $replacements |
  [."capacity-rows"[]|select(.kind=="sdk")] as $sdk |
  ."qisa-controls" as $q |
  gate(.workflow==null or ($q.folded.file_sha256==.workflow.folded_sha256 and
       $q.folded.test_family==false and $q.folded.words+1==$q.phase.words);"scheduled handoff") |
  [.capacity.images[1:][]|.decoded] as $opt |
  gate($cpu.scalar_comparisons==4096 and $cpu.max_abs_cpu<1e-11 and $cpu.decoded==64 and $cpu.control[0]==null;"CPU comparison") |
  gate($app.issued==64 and $app.readback_issued==64 and $app.readback_stripped==64 and $app.max_abs_z<1e-11;"native comparison") |
  gate($canonical.rebuilt_same_as_base and $canonical.source_copies_mapping_to_base==64 and $canonical.detected[0]==null;"canonical control") |
  gate($opt==[range(64)] and .capacity.control.before==162 and .capacity.control.after==160 and .capacity.control.decoded==37;"optimizer") |
  gate($q.phase.file_sha256==.build.phase.image_sha256 and $q.phase.test_family==false and
       ($q.controls|length)==6 and all($q.controls[]; if .name|endswith("base.aqi")
       then .readback==[null,24] else .readback==[37,0] end);"external reader controls") |
  gate((.capacity.sdk_examples|length)==9 and ($sdk|length)==9 and
       (.capacity.sdk_examples as $data | all($sdk[]; .sha256==$data[.name].file_sha256 and
              .loose_pair_bound==$data[.name].ry_or_rz_pairs_upper_bound and .loose_pair_bound<64 and
              $data[.name].test_family==false)) and any(."capacity-rows"[];.kind=="study" and .independent_local_pairs==64);"capacity") |
  gate(.controls.models.hadamard.min_distance==32 and .controls.threshold==10 and
       $uniform.trials==1048576 and ((.theory.uniform_any_id-.controls.uniform_bound_all_candidates)|fabs)<1e-18;"noise model") |
  gate(($native|length)==6 and ($native|map(.matched_vectors_against_base)|add)==108 and
       all($native[];.carrier==[false,true,true,false] and .independent_signature=="valid" and .wrong_key_rejected) and
       .llvm.recognized==18 and .llvm.unmarked==18;"LLVM") |
  gate(($replacements|length)==7 and all($replacements[];.signature=="valid" and .result=="failed") and
       (.binding.cases|map(select(.label=="initial" or .label=="after_restore" or .label=="next_generation")|
              select(.integrity=="valid" and .signature=="valid" and .history=="valid"))|length)==3;"signature or replacement") |
  gate(([.crypto|to_entries[]|select(.key|startswith("block_"))|.value.rejected|length]|add)==24 and
       (.open37.rejected|length)==5 and (.open38.rejected|length)==5;"external EVP controls") |
  (.device.equivalence[0].observation.device) as $device |
  gate(.resident==null or ($device!=null and
       any(.resident.cases[]; .flips==8 and .gates==113 and .submits>0 and .retained_queue_bytes==0 and
           .max_abs_moments<1e-5 and (.blocks|length)==20));"resident hardware evidence") |
  {status:"replayed",reference:"FileVeil aether-ip-20261215, original offline Python harness in isolated copy, disposable identities",
   version:.version,seeds:{trial_order:20261215,noise:33295470,snapshot:731},
   semantics_and_fingerprint:[
     {variant:"QISA",semantics:{method:"CPU 8 bindings x 8 observables per copy",comparisons:4096,atol:1e-11,max_abs:$cpu.max_abs_cpu},
      fingerprint:measured(64;$cpu.decoded)},
     {variant:"native",semantics:{method:"8 Z expectations per copy",max_abs:([.embedded.images[].linked.max_abs_z]|max),atol:1e-11},
      fingerprint:measured(64;$app.readback_issued)},
     {variant:"stripped",semantics:{method:"8 Z expectations per copy",max_abs:([.embedded.images[].stripped.max_abs_z]|max),atol:1e-11},
      fingerprint:measured(64;$app.readback_stripped)},
     {variant:"qu_optimize",semantics:{method:"exact optimized operation and parameter list vs reference",positive_control:.capacity.control},
      fingerprint:measured(64;($opt|length))},
     {variant:"canonical_order",semantics:{method:"64 canonical sources coincide. Unique rebuild byte-identical to observed unmarked reference",
       same_image:$canonical.rebuilt_same_as_base,unique_rebuilds:$canonical.distinct_normalized_sources},
      fingerprint:(measured(64;0)+{distance:$canonical.detected[1],attribution:"explicit_rejection"})}],
   capacity:{installed_examples:($sdk|length),supported:([$sdk[]|select(.net_payload_bits>0)]|length),
     scheduled_reader:(if .workflow then {status:"unsupported_layout",input:$q.folded} else null end),
     largest_loose_bound:($sdk|map(.loose_pair_bound)|max),positions_required:64,code_overhead:58,identifier_bits:6,
     scope:"Conservative adjacent equal rotation and parameter pairs, disjoint targets, no branch into pair, no gate reuse. The external reader only supports the study layout."},
   noise:{iid:($noise+{correct_wilson95:wilson($noise.correct;$noise.trials),wrong_wilson95:wilson($noise.wrong_id;$noise.trials)}),
     uniform_any_of_64:($uniform+{wilson95:wilson($uniform.candidates;$uniform.trials)}),
     correlated_circular_blocks_on_id37:.blocks,correlated_scope:"Exact enumeration over all starts, no sampling CI. Reproducers in controls/blocks.ndjson.",
     qisa:{unmarked_rejected:3,unmarked_wrong_id:0,marked_correct:3,installed_out_of_layout:9,
       phase:"unsupported_layout",scope:"4, 8 and 16 wires share the same clean order. Unsupported layouts are excluded from ID trials.",
       details:"qisa-controls.json"},
     unmarked_native:(.negatives|del(.rows)|. + {wilson95_descriptive_only:wilson(.detected;.n),
       scope:"FileVeil native packet detector. Related builds are not IID. No deployment bound and no evidence about the QISA reader.",
       details:"negatives.json"})},
   llvm:{original_checks:($native|map(.matched_vectors_against_base)|add),
     original_rows:[$native[]|{opt,source_sha256,matched_vectors_against_base,bytes_added,carrier,independent_signature,fileveil_results}],
     supplemental:{variants:(.llvm.rows|length),recognized:.llvm.recognized,negative_controls:.llvm.unmarked,
       details:"llvm.json",scope:.llvm.scope}},
   release:{trust:"local lab key only",signed_versions:2,verified_files_per_version:6,
      replacements:[$replacements[]|{label,signature,integrity,result}],original_restored:true},
   cost:{bytes_added:$app.bytes_added,stripped_added:$app.bytes_added_stripped,paired_n:$app.paired_delta_pct.n,
       paired_delta_pct:[$app.paired_delta_pct.median,.paired.paired_delta_pct],first_bootstrap95:$app.descriptive_bootstrap_median_pct,
       timing:.paired.scope,packages:.packages,interpretation:"Descriptive timings. No speedup claim."},
   cryptography:{implementation:.crypto.engine,scope:"external OpenSSL EVP through original FFI. Independent experimental keys, no authenticated publisher identity.",
       invalid_inputs_rejected:24,combined_rejections:10,missing_manifest_exit:2,
       copied_simulator_snapshots:[.mutations.self_created_snapshots.coin[]|select(.resumed_twice)]|length},
   timing:{integer_already_unmasked_ns:.phase.median_runs_llvm["8"].walsh_ns,
       resident:(if .resident then (.resident.cases[]|select(.flips==8)|del(.blocks)|
       . + {status:"hardware_measured",device:$device,observables:64,cpu_per_block:128,metal_per_block:8,warmups:2,
       scope:"Excludes session creation, launch and oracle compilation. CPU FP64 vs Metal FP32."})
       else {status:"unverified",reason:"FV_METAL not enabled"} end)}}
  end;
reduce inputs as $v ({}; .[(input_filename|split("/")|last|split(".json")[0])]=$v) |
{schema:"aether.fileveil.comparison.v1",
 reported_baseline:{origin:"FileVeil aether-ip-20261215 REPORT.zh-CN.md",copies:64,
   identified:{native:64,stripped:64,optimized:64,canonical:0},cpu_comparisons:4096,sdk_supported_of_9:0,
   iid_recovery_percent:94.84,uniform_any_per_million:0.639,uniform_observed:[0,1048576],
   llvm_checks:108,replacements:7,versions:2,embedded_bytes_added:0,paired_delta_pct:[-0.18,-0.12],
   cpu_us:[8.91,10.39],metal_us:[1715.50,1758.75],integer_unmasked_ns:141},
 this_run:{independent:{build:.build,capacity:."capacity-rows",theory:.theory,known_answers:.openssl,
    workflow:.workflow},external:external}}
