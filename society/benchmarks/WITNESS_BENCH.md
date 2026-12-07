# Benchmark witness — 2026-12-07T09:45:00Z

- ok_all: `True`
- aggregate_score: `0.89`
- delta_vs_previous: `-0.0201`

- `fft_microbench` ok=True score=1.0 err=6.253262709264633e-12 s=0.001482 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `fft_stress_microbench` ok=True score=0.7126 err=7.367024535821709e-11 s=0.006917 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `autodiff_microbench` ok=True score=1.0 err=6.47925602059729e-11 s=7.8e-05 impl=autodiff_reverse_tape_v1
- `lemma_microbench` ok=True score=0.8684 err=0.0 s=0.664947 impl=lemma_impl_v2_basic10_hard187
- `kinematics_microbench` ok=True score=0.8688 err=0.0 s=7.4e-05 impl=kinematics_impl_v1_enabled5

