//! Shares and cent-denominated balances only. Reject overflow and short positions.
mod browser;
mod inventory;
mod gpu;
mod historical;
mod profit;
mod resources;
#[no_mangle]
pub extern "C" fn target(nav: i64, price: i64, weight: i64, limit: i64) -> i64 {
    if nav <= 0 || price <= 0 || !(1..=10_000).contains(&limit) || !(0..=limit).contains(&weight) {
        return -1;
    }
    (nav as i128 * weight as i128 / (price as i128 * 10000)) as i64
}
#[no_mangle]
pub extern "C" fn execution_price(price: i64, qty: i64, bps: i64) -> i64 {
    if price <= 0 || qty == 0 || !(0..=1000).contains(&bps) {
        return -1;
    }
    let impact = (price as i128 * bps as i128 + 9999) / 10000;
    let fill = price as i128 + (qty.signum() as i128) * impact;
    i64::try_from(fill).ok().filter(|x| *x > 0).unwrap_or(-1)
}
#[no_mangle]
pub extern "C" fn settle(cash: i64, held: i64, qty: i64, price: i64, fee: i64) -> i64 {
    if cash < 0
        || held < 0
        || qty == 0
        || price <= 0
        || fee < 0
        || held.checked_add(qty).is_none_or(|q| q < 0)
    {
        return -1;
    }
    let balance = cash as i128 - qty as i128 * price as i128 - fee as i128;
    i64::try_from(balance)
        .ok()
        .filter(|x| *x >= 0)
        .unwrap_or(-1)
}
/// Additional whole shares after reserving cash, remaining exposure, and
/// worst-case loss. Inputs already exclude existing and in-flight exposure.
#[no_mangle]
pub extern "C" fn risk_lot(
    cash: i64,
    room: i64,
    budget: i64,
    ask: i64,
    loss: i64,
    fee: i64,
    capacity: i64,
) -> i64 {
    if cash < 0 || room < 0 || budget < 0 || ask <= 0 || loss <= 0 || fee < 0 || capacity < 0 {
        return -1;
    }
    let net = (cash - fee).max(0);
    let risk = (budget - fee.saturating_mul(2)).max(0);
    capacity.min(net.min(room) / ask).min(risk / loss)
}

/// A protective floor can ratchet up but never down. Rebase splits first.
#[no_mangle]
pub extern "C" fn protection(prior: i64, cost: i64, peak: i64, stop: i64, trail: i64) -> i64 {
    if prior < 0
        || cost <= 0
        || peak <= 0
        || !(1..10000).contains(&stop)
        || !(1..=10000).contains(&trail)
    {
        return -1;
    }
    let floor = |px: i64, bp: i64| ((px as i128 * (10000 - bp) as i128 + 9999) / 10000) as i64;
    prior.max(floor(cost, stop)).max(floor(peak, trail))
}

/// Maximum additional long weight under a portfolio variance ceiling.
/// Treat any invalid covariance or existing breach as a veto on new exposure.
#[no_mangle]
pub extern "C" fn variance_room(current: f64, cross: f64, asset: f64, cap: f64) -> f64 {
    if ![current, cross, asset, cap].iter().all(|x| x.is_finite())
        || current < 0.0 || current >= cap || asset <= 0.0 || cap > 1.0
        || cross * cross > current * asset + 1e-12
    {
        return 0.0;
    }
    let room = ((cross * cross + asset * (cap - current)).sqrt() - cross) / asset;
    room.clamp(0.0, 1.0)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn incremental_variance() {
        assert!((variance_room(0.01, 0.02, 0.04, 0.0225) - 0.25).abs() < 1e-10);
        assert_eq!(variance_room(0.01, 1.0, 0.04, 0.0225), 0.0);
        assert_eq!(variance_room(0.02, 0.0, 0.04, 0.01), 0.0);
        assert_eq!(variance_room(0.0, f64::NAN, 0.04, 0.01), 0.0);
    }
    #[test]
    fn stop_and_risk_are_monotonic() {
        assert_eq!(protection(0, 10000, 12000, 400, 500), 11400);
        assert_eq!(protection(11400, 10000, 12000, 400, 900), 11400);
        assert_eq!(protection(0, i64::MAX, 1, 0, 1), -1);
        assert_eq!(risk_lot(10000, 8000, 700, 1000, 100, 100, 20), 5);
        assert_eq!(risk_lot(10000, 8000, 700, 1000, 200, 100, 20), 2);
        assert_eq!(risk_lot(10000, 8000, 700, 1000, 200, i64::MAX, 20), 0);
        assert_eq!(risk_lot(10000, 8000, 700, 1000, 0, 100, 20), -1);
    }
    #[test]
    fn hands_checked() {
        let cash = settle(1_000_000, 0, 10, 10010, 100);
        assert_eq!(cash, 899_800);
        assert_eq!(settle(cash, 10, -10, 10290, 100), 1_002_600);
        assert_eq!(execution_price(10001, -1, 5), 9995);
        assert_eq!(execution_price(10001, 1, 5), 10007);
    }
    #[test]
    fn risk() {
        assert_eq!(target(10000, 5, 1100, 1000), -1);
        assert_eq!(target(10000, 5, 1000, 1000), 200);
        assert_eq!(settle(0, 0, -2, 200, 1), -1);
        assert_eq!(settle(0, 0, 1, 200, 0), -1);
        assert_eq!(settle(i64::MAX, 1, -1, 1, 0), -1);
    }

    #[test]
    fn round_trip_never_mints_cash() {
        for price in [1, 99, 100, 10001, 1000001] {
            for bps in [0, 1, 5, 15, 1000] {
                let ask = execution_price(price, 1, bps);
                let bid = execution_price(price, -1, bps);
                assert!(ask >= price && bid <= price);
                if bid > 0 {
                    let start = 100_000_000;
                    let available = settle(start, 0, 7, ask, 100);
                    assert_eq!(
                        settle(available, 7, -7, bid, 100),
                        start - 200 - 7 * (ask - bid)
                    );
                }
            }
        }
    }

    #[test]
    fn reject_overflow_before_cast_or_trade() {
        assert_eq!(execution_price(i64::MAX, 1, 1), -1);
        assert_eq!(execution_price(1, -1, 1), -1);
        assert_eq!(settle(i64::MAX, i64::MAX, 1, 1, 0), -1);
        assert_eq!(target(i64::MAX, 1, 10000, 10000), i64::MAX);
        assert_eq!(settle(0, i64::MAX, i64::MIN, i64::MAX, 100), -1);
    }
}
