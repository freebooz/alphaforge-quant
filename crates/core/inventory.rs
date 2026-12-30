//! Read-only counters for the local data service. Unknown measurements are -1.
use std::{
    collections::VecDeque,
    ffi::{c_char, CStr},
    fs,
    path::Path,
    sync::Mutex,
};

fn tree(path: &Path) -> Option<i64> {
    let meta = fs::symlink_metadata(path).ok()?;
    if meta.is_symlink() {
        return Some(0);
    }
    if meta.is_file() {
        return i64::try_from(meta.len()).ok();
    }
    let mut sum = 0i64;
    for e in fs::read_dir(path).ok()? {
        sum = sum.checked_add(tree(&e.ok()?.path())?)?;
    }
    Some(sum)
}

/// # Safety
/// Input is a borrowed NUL terminated path for the duration of this call.
#[no_mangle]
pub unsafe extern "C" fn afq_tree_bytes(path: *const c_char) -> i64 {
    if path.is_null() {
        return -1;
    }
    unsafe { CStr::from_ptr(path) }
        .to_str()
        .ok()
        .and_then(|s| tree(Path::new(s)))
        .unwrap_or(-1)
}

#[derive(Default)]
struct Stats {
    active: i64,
    total: i64,
    rows: i64,
    samples: VecDeque<i64>,
}
static QUERY: Mutex<Option<Stats>> = Mutex::new(None);

#[no_mangle]
pub extern "C" fn afq_query_time(micros: i64, rows: i64) {
    if let Ok(mut lock) = QUERY.lock() {
        let s = lock.get_or_insert_with(Stats::default);
        if micros < 0 {
            s.active += 1;
            return;
        }
        s.active = (s.active - 1).max(0);
        s.total += 1;
        s.rows += rows.max(0);
        if s.samples.len() >= 512 {
            s.samples.pop_front();
        }
        s.samples.push_back(micros);
    }
}

fn pair(src: &str, read: &str, write: &str) -> [i64; 2] {
    [read, write].map(|key| {
        src.lines()
            .find_map(|line| {
                line.strip_prefix(key)?
                    .split_whitespace()
                    .next()?
                    .parse()
                    .ok()
            })
            .unwrap_or(-1)
    })
}
fn network(text: &str) -> [i64; 2] {
    let mut total = None;
    for line in text.lines() {
        if let Some((iface, values)) = line.split_once(':') {
            if iface.trim() == "lo" {
                continue;
            }
            let cols: Vec<&str> = values.split_whitespace().collect();
            if cols.len() < 9 {
                continue;
            }
            if let (Ok(rx), Ok(tx)) = (cols[0].parse::<i64>(), cols[8].parse::<i64>()) {
                let sum = total.get_or_insert([0i64; 2]);
                sum[0] += rx;
                sum[1] += tx;
            }
        }
    }
    total.unwrap_or([-1; 2])
}

/// # Safety
/// The caller supplies space for at least 12 signed 64 bit counters.
#[no_mangle]
pub unsafe extern "C" fn afq_inventory_counters(out: *mut i64, len: usize) {
    if out.is_null() || len < 12 {
        return;
    }
    let dst = unsafe { std::slice::from_raw_parts_mut(out, 12) };
    dst.fill(-1);
    if let Ok(lock) = QUERY.lock() {
        if let Some(s) = lock.as_ref() {
            let mut sorted: Vec<_> = s.samples.iter().copied().collect();
            sorted.sort_unstable();
            dst[0] = s.active;
            dst[1] = s.total;
            dst[2] = s.rows;
            if !sorted.is_empty() {
                dst[3] = sorted[(sorted.len() * 95).div_ceil(100) - 1];
            }
        }
    }
    let read = |p| fs::read_to_string(p).unwrap_or_default();
    dst[4..6].copy_from_slice(&pair(&read("/proc/self/io"), "read_bytes:", "write_bytes:"));
    dst[6..8].copy_from_slice(&network(&read("/proc/net/dev")));
    dst[8..10].copy_from_slice(&pair(&read("/proc/self/status"), "Threads:", "VmRSS:"));
    let io = read("/sys/fs/cgroup/io.stat");
    for (i, key) in ["rbytes=", "wbytes="].iter().enumerate() {
        let mut values = io
            .split_whitespace()
            .filter_map(|v| v.strip_prefix(key)?.parse::<i64>().ok())
            .peekable();
        if values.peek().is_some() {
            dst[10 + i] = values.sum()
        }
    }
}
#[test]
fn no_invented_values() {
    assert_eq!(network("lo: 11 0 0 0 0 0 0 0 12"), [-1, -1]);
    assert_eq!(network("eth0: 11 0 0 0 0 0 0 0 12"), [11, 12]);
    assert_eq!(
        pair("read_bytes: 0", "read_bytes:", "write_bytes:"),
        [0, -1]
    );
}
