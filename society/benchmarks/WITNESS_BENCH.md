# Benchmark witness — 2026-12-08T10:03:33Z

- ok_all: `True`
- aggregate_score: `0.9157`
- delta_vs_previous: `-0.0131`

- `fft_microbench` ok=True score=1.0 err=6.253262709264633e-12 s=0.001363 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `fft_stress_microbench` ok=True score=0.712 err=7.367024535821709e-11 s=0.006945 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `autodiff_microbench` ok=True score=1.0 err=6.47925602059729e-11 s=7.1e-05 impl=autodiff_reverse_tape_v1
- `lemma_microbench` ok=True score=0.8665 err=0.0 s=0.799765 impl=lemma_impl_v2_basic10_hard195
- `kinematics_microbench` ok=True score=1.0 err=0.0 s=0.02734 impl=kinematics_impl_v1_enabled11

