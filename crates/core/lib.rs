//! Shares and cent-denominated balances only. Reject overflow and short positions.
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
#[cfg(test)]
mod tests {
    use super::*;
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
}
