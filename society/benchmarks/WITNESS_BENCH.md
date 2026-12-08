# Benchmark witness — 2026-12-08T06:43:19Z

- ok_all: `True`
- aggregate_score: `0.9075`
- delta_vs_previous: `-0.0102`

- `fft_microbench` ok=True score=1.0 err=6.253262709264633e-12 s=0.001867 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `fft_stress_microbench` ok=True score=0.6725 err=7.367024535821709e-11 s=0.009185 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `autodiff_microbench` ok=True score=1.0 err=6.47925602059729e-11 s=0.000108 impl=autodiff_reverse_tape_v1
- `lemma_microbench` ok=True score=0.865 err=0.0 s=0.951075 impl=lemma_impl_v2_basic10_hard195
- `kinematics_microbench` ok=True score=1.0 err=0.0 s=0.035551 impl=kinematics_impl_v1_enabled11

