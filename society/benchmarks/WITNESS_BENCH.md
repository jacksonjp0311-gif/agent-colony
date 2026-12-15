# Benchmark witness — 2026-12-15T23:16:32Z

- ok_all: `True`
- aggregate_score: `0.9216`
- delta_vs_previous: `-0.0042`

- `fft_microbench` ok=True score=1.0 err=6.253262709264633e-12 s=0.001194 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `fft_stress_microbench` ok=True score=0.7414 err=7.367024535821709e-11 s=0.005877 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `autodiff_microbench` ok=True score=1.0 err=6.47925602059729e-11 s=7.1e-05 impl=autodiff_reverse_tape_v1
- `lemma_microbench` ok=True score=0.8665 err=0.0 s=0.804433 impl=lemma_impl_v2_basic10_hard195
- `kinematics_microbench` ok=True score=1.0 err=0.0 s=0.026836 impl=kinematics_impl_v1_enabled11

