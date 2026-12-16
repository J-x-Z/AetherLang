# Treat the transfer as data. Do not execute a binary from the producer.
# Verify the specific phase(0.7, 0.2) fixture with the independent solution
# cos(t/2) exp(-iz/2)|00> + sin(t/2) exp(iz/2)|11>, z = phi + 0.125.
def fail_if($condition; $why): if $condition then error($why) else . end;
# jq can retain decimal spelling. Compare the exact binary64 values
# used by the producer without widening either declared tolerance.
def tolerances($n): .abs_tol+0==$n and .rel_tol+0==$n;
def bound($kind):
    .schema=="aether.equiv/1" and .object==$kind and .status=="numerical" and
    .left_sha256==$input and .right_sha256==$image and
    tolerances(1e-12);
def key: del(.setup_ns,.first_ns,.p50_ns,.p95_ns);
def analytic:
    (0.35|cos) as $a | (0.35|sin) as $b |
    (0.1625|cos) as $c | (0.1625|sin) as $s |
    [$a*$c,-($a*$s),0,0,0,0,$b*$c,$b*$s];

fail_if(any([$run,$eq,$observable,$operator,$value,$prices,$cap][]; length!=1); "ambiguous receipt") |
$run[0] as $r | $eq[0] as $e | $operator[0] as $u | $observable[0] as $m |
fail_if((($u|bound("unitary")) and $u.assumptions=="absolute phase" and
         $u.scope.checked==32 and ($m|bound("process")) and $m.scope.checked>0)|not;
         "unbound equivalence result") |
fail_if(($r.status=="ok" and $r.requested=="auto" and $r.program_sha256==$image and
         $r.output_sha256==$bytes and $r.output_bytes==32 and $r.fallback==false and
         $r.output=="state" and $r.profile.precision==32 and $r.profile.batch==1 and
         $r.reason=="measured_with_setup" and $prices[0].schema=="aether.cost/1" and
         any($prices[0].points[]; (.first_ns+.setup_ns) as $ns |
            (key==($r.profile|key)) and any($r.candidates[];
                .engine==$r.selected and .reason=="eligible" and .estimate_ns==$ns)))|not;
         "unbound scheduled result") |
fail_if(($e.object=="tensor" and $e.status=="numerical" and $e.scope.checked==8 and
         ($e|tolerances(2e-6)) and ($value[0]|length)==8 and
         ($e.argv[3]|fromjson|length)==8 and ($e.argv[4]|fromjson)==$value[0])|not; "unbound readback") |
analytic as $exact |
[($e.argv[3]|fromjson),$value[0]] as $states |
[$states[] as $v | range(8) as $i | ($exact[$i]-$v[$i]|fabs)] | max as $error |
fail_if(($error<=2e-6)|not; "analytic state mismatch") |
{phase_sha256:$input,folded_sha256:$image,output_sha256:$bytes,execution:$r,
 calibration:$prices[0].points,unitary:$u.scope,process:$m.scope,
 analytic:{states:2,components_each:8,abs_tol:2e-6,max_abs:$error},comparison:$e,
 attribution:"not_attempted",watermark_added:false,
 capacity:(if $cap[0].independent_local_pairs<64 then "insufficient_independent_pairs"
           else "requires_external_verification" end)}
