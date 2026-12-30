//! Seek into a sorted daily series, including repeated dates.
#[no_mangle]
pub unsafe extern "C" fn afq_date_bound(days: *const i64, len: usize, key: i64) -> usize {
    if days.is_null() || len == 0 {
        return 0;
    }
    // SAFETY: the caller owns an array of len day keys for this call.
    let days = unsafe { std::slice::from_raw_parts(days, len) };
    days.partition_point(|day| *day < key)
}

#[test]
fn bounds() {
    let days = [20240102, 20240102, 20240105];
    for (key, expected) in [(20240101, 0), (20240102, 0), (20240103, 2), (20240106, 3)] {
        assert_eq!(unsafe { afq_date_bound(days.as_ptr(), days.len(), key) }, expected);
    }
}
