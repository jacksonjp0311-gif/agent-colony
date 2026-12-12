# Benchmark witness — 2026-12-12T12:17:31Z

- ok_all: `True`
- aggregate_score: `0.9074`
- delta_vs_previous: `-0.0104`

- `fft_microbench` ok=True score=1.0 err=6.253262709264633e-12 s=0.001857 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `fft_stress_microbench` ok=True score=0.6722 err=7.367024535821709e-11 s=0.009208 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `autodiff_microbench` ok=True score=1.0 err=6.47925602059729e-11 s=0.000121 impl=autodiff_reverse_tape_v1
- `lemma_microbench` ok=True score=0.865 err=0.0 s=0.948664 impl=lemma_impl_v2_basic10_hard195
- `kinematics_microbench` ok=True score=1.0 err=0.0 s=0.035564 impl=kinematics_impl_v1_enabled11

