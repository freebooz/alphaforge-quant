//! Path summaries on a bounded batch of circular block starts chosen by the caller.
/// # Safety
/// Inputs are contiguous arrays of n returns and paths * ceil(horizon/block)
/// start indices. Output is disjoint and writable for paths * 5 doubles.
#[no_mangle]
pub unsafe extern "C" fn profit_paths(
    returns: *const f64,
    n: usize,
    starts: *const u32,
    paths: usize,
    horizon: usize,
    block: usize,
    output: *mut f64,
) -> i32 {
    if returns.is_null()
        || starts.is_null()
        || output.is_null()
        || !(1..=100_000).contains(&n)
        || !(1..=2048).contains(&paths)
        || !(1..=4096).contains(&horizon)
        || !(1..=n).contains(&block)
    {
        return -1;
    }
    let r = std::slice::from_raw_parts(returns, n);
    let k = horizon.div_ceil(block);
    let offsets = std::slice::from_raw_parts(starts, paths * k);
    let out = std::slice::from_raw_parts_mut(output, paths * 5);
    if r.iter().any(|v| !v.is_finite() || *v <= -1.0) || offsets.iter().any(|v| *v as usize >= n) {
        return -2;
    }
    for (ix, row) in offsets.chunks_exact(k).zip(out.chunks_exact_mut(5)) {
        let (mut nav, mut peak, mut dd) = (1.0_f64, 1.0_f64, 0.0_f64);
        let (mut streak, mut longest, mut recovery) = (0, 0, 0);
        let mut high_at = 0;
        for d in 0..horizon {
            let x = r[(ix[d / block] as usize + d % block) % n];
            nav *= 1.0 + x;
            if !nav.is_finite() {
                return -3;
            }
            streak = if x < 0.0 { streak + 1 } else { 0 };
            longest = longest.max(streak);
            if nav >= peak {
                if d > high_at {
                    recovery = recovery.max(d + 1 - high_at);
                }
                peak = nav;
                high_at = d + 1;
            }
            dd = dd.max(1.0 - nav / peak);
        }
        row.copy_from_slice(&[
            nav - 1.0,
            dd,
            longest as f64,
            recovery as f64,
            (nav < peak) as u8 as f64,
        ]);
    }
    0
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn recovery_and_censoring() {
        let mut out = [0.0; 10];
        let code = unsafe {
            profit_paths(
                [0.25, -0.5, 1.0].as_ptr(),
                3,
                [0, 2].as_ptr(),
                2,
                3,
                3,
                out.as_mut_ptr(),
            )
        };
        assert_eq!(code, 0);
        assert_eq!(out, [0.25, 0.5, 1.0, 2.0, 0.0, 0.25, 0.5, 1.0, 0.0, 1.0]);
    }
}
