# Benchmark witness — 2026-12-24T01:14:27Z

- ok_all: `True`
- aggregate_score: `0.922`
- delta_vs_previous: `-0.0061`

- `fft_microbench` ok=True score=1.0 err=6.253262709264633e-12 s=0.001211 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `fft_stress_microbench` ok=True score=0.7433 err=7.367024535821709e-11 s=0.00582 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `autodiff_microbench` ok=True score=1.0 err=6.47925602059729e-11 s=7.2e-05 impl=autodiff_reverse_tape_v1
- `lemma_microbench` ok=True score=0.8665 err=0.0 s=0.800897 impl=lemma_impl_v2_basic10_hard195
- `kinematics_microbench` ok=True score=1.0 err=0.0 s=0.026937 impl=kinematics_impl_v1_enabled11

