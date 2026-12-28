# Benchmark witness — 2026-12-28T12:38:45Z

- ok_all: `True`
- aggregate_score: `0.9084`
- delta_vs_previous: `-0.0138`

- `fft_microbench` ok=True score=1.0 err=6.253262709264633e-12 s=0.001813 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `fft_stress_microbench` ok=True score=0.6763 err=7.367024535821709e-11 s=0.008909 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `autodiff_microbench` ok=True score=1.0 err=6.47925602059729e-11 s=0.000101 impl=autodiff_reverse_tape_v1
- `lemma_microbench` ok=True score=0.8655 err=0.0 s=0.897553 impl=lemma_impl_v2_basic10_hard195
- `kinematics_microbench` ok=True score=1.0 err=0.0 s=0.032259 impl=kinematics_impl_v1_enabled11

