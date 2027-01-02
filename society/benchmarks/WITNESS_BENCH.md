# Benchmark witness — 2027-01-02T07:32:25Z

- ok_all: `True`
- aggregate_score: `0.9215`
- delta_vs_previous: `-0.0061`

- `fft_microbench` ok=True score=1.0 err=6.253262709264633e-12 s=0.001227 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `fft_stress_microbench` ok=True score=0.7408 err=7.367024535821709e-11 s=0.005897 impl=fft_impl_cooley_tukey_iter_v1_slow0
- `autodiff_microbench` ok=True score=1.0 err=6.47925602059729e-11 s=7.2e-05 impl=autodiff_reverse_tape_v1
- `lemma_microbench` ok=True score=0.8666 err=0.0 s=0.794837 impl=lemma_impl_v2_basic10_hard195
- `kinematics_microbench` ok=True score=1.0 err=0.0 s=0.027058 impl=kinematics_impl_v1_enabled11

