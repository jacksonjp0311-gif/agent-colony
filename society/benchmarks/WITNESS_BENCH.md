# Benchmark witness — 2026-12-12T15:47:07Z

- ok_all: `True`
- aggregate_score: `0.9174`
- delta_vs_previous: `-0.0141`

- `fft_microbench` ok=True score=1.0 err=6.253262709264633e-12 s=0.001375 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `fft_stress_microbench` ok=True score=0.7195 err=7.367024535821709e-11 s=0.006637 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `autodiff_microbench` ok=True score=1.0 err=6.47925602059729e-11 s=8.4e-05 impl=autodiff_reverse_tape_v1
- `lemma_microbench` ok=True score=0.8676 err=0.0 s=0.717637 impl=lemma_impl_v2_basic10_hard195
- `kinematics_microbench` ok=True score=1.0 err=0.0 s=0.024299 impl=kinematics_impl_v1_enabled11

