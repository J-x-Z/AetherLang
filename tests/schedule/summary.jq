def median: sort | .[((length-1)/2|floor)];
def stats: {
    cases:length,
    selected:(group_by(.engine)|map({key:.[0].engine,value:length})|from_entries),
    slower_choices:(map(select(.policy_regret>0))|length),
    slower_fraction:((map(select(.policy_regret>0))|length)/length),
    slower_observed_fraction:((map(select(.observed_ratio>1))|length)/length),
    median_regret:(map(.policy_regret)|median),
    worst_choice:(max_by(.policy_regret)|{id,engine,best,policy_regret}),
    worst_observed:(max_by(.observed_ratio)|{id,engine,best,observed_ratio}),
    sum_auto_ns:(map(.auto_ns)|add),sum_cpu_ns:(map(.cpu_ns)|add),sum_best_ns:(map(.best_ns)|add),
    median_decision_ns:(map(.decision_ns)|median),
    median_identity_ns:(map(.identity_ns)|median),
    median_cache_ns:(map(.cache_ns)|median),
    median_probe_ns:(map(.probe_ns)|median)
};
{all:stats, by_scope:(group_by([.scope,.goal])|map({scope:.[0].scope,goal:.[0].goal,stats:stats}))}
