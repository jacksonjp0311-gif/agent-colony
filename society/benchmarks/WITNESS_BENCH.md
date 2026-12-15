# Benchmark witness — 2026-12-15T05:49:17Z

- ok_all: `True`
- aggregate_score: `0.9179`
- delta_vs_previous: `-0.019`

- `fft_microbench` ok=True score=1.0 err=6.253262709264633e-12 s=0.001353 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `fft_stress_microbench` ok=True score=0.7216 err=7.367024535821709e-11 s=0.006556 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `autodiff_microbench` ok=True score=1.0 err=6.47925602059729e-11 s=8.1e-05 impl=autodiff_reverse_tape_v1
- `lemma_microbench` ok=True score=0.8677 err=0.0 s=0.710189 impl=lemma_impl_v2_basic10_hard195
- `kinematics_microbench` ok=True score=1.0 err=0.0 s=0.024316 impl=kinematics_impl_v1_enabled11

