//! Pure matching primitives. No clock, order transport or implicit liquidity.
use super::execution_price;

/// Signed executable shares after consuming a shared market event.
#[no_mangle]
pub extern "C" fn historical_match(
    remaining: i64,
    capacity: i64,
    consumed: i64,
    reference: i64,
    adverse_bp: i64,
    limit: i64,
    fill_or_kill: i64,
) -> i64 {
    if remaining == 0
        || remaining == i64::MIN
        || consumed < 0
        || capacity <= consumed
        || limit < 0
        || limit == reference
        || !(0..=1).contains(&fill_or_kill)
    {
        return 0;
    }
    let qty = remaining.abs().min(capacity - consumed) * remaining.signum();
    let price = execution_price(reference, qty, adverse_bp);
    if price <= 0
        || (fill_or_kill == 1 && qty != remaining)
        || (limit != 0
            && if qty > 0 {
                price > limit
            } else {
                price < limit
            })
    {
        return 0;
    }
    qty
}

/// A pre-existing long bracket. +/- identifies the stop/take side. The opening
/// print has precedence. An intrabar stop is only a trigger, not a fill.
#[no_mangle]
pub extern "C" fn historical_trigger(
    open: i64,
    high: i64,
    low: i64,
    stop: i64,
    take: i64,
    best: i64,
) -> i64 {
    if stop <= 0 || take <= stop || low <= 0 || open < low || open > high {
        return 0;
    }
    if open <= stop {
        return -1;
    }
    if open >= take {
        return 1;
    }
    if low <= stop && (high < take || best == 0) {
        return -2;
    }
    if high >= take {
        return 2;
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn one_pool_and_price_protection() {
        let a = historical_match(3000, 5000, 0, 10000, 5, 10005, 0);
        let b = historical_match(4000, 5000, a, 10000, 5, 0, 0);
        assert_eq!(a + b, 5000);
        assert_eq!(historical_match(4000, 5000, a, 10000, 5, 0, 1), 0);
        assert_eq!(historical_match(1, 9, 0, 9800, 1, 9800, 0), 0);
        assert_eq!(historical_match(-1, 9, 0, 9800, 1, 9800, 0), 0);
        assert_eq!(historical_match(-9, 9, 1, 9800, 0, 9800, 0), 0);
        assert_eq!(historical_match(9, 9, 1, 9800, 0, 9800, 0), 0);
        assert_eq!(historical_match(-9, 9, 1, 9801, 0, 9800, 0), -8);
        assert_eq!(historical_match(i64::MIN, 9, 0, 9800, 1, 0, 0), 0);
    }
    #[test]
    fn gap_before_extremes() {
        assert_eq!(historical_trigger(85, 110, 80, 95, 108, 1), -1);
        assert_eq!(historical_trigger(100, 110, 90, 95, 108, 0), -2);
        assert_eq!(historical_trigger(100, 110, 90, 95, 108, 1), 2);
    }
}
