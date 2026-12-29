//! Read-only resource counters for the host bridge and Linux services.
//! All unavailable counters are -1. CPU utilization is a fraction, process CPU is cores.
use std::ffi::{c_char, CStr};
use std::sync::Mutex;
use std::time::{Duration, Instant};

#[repr(C)]
pub struct Process {
    pub seconds: f64,
    pub rss: i64,
    pub peak: i64,
}

#[repr(C)]
pub struct System {
    pub cpu_count: i64,
    pub cpu_limit: f64,
    pub memory_limit: i64,
    pub memory_free: i64,
    pub cpu_utilization: f64,
    pub cpu_cores: f64,
}

#[derive(Clone, Copy)]
struct Tick {
    at: Instant,
    process: f64,
    cpu: Option<(u64, u64)>, // total, idle
}

impl Tick {
    fn read() -> Self {
        Self {
            at: Instant::now(),
            process: os::cpu_seconds(),
            cpu: os::cpu_ticks(),
        }
    }

    fn rates(self, prev: Self) -> (f64, f64) {
        let elapsed = self.at.saturating_duration_since(prev.at).as_secs_f64();
        let cores = if elapsed > 0. && prev.process >= 0. && self.process >= prev.process {
            (self.process - prev.process) / elapsed
        } else {
            -1.
        };
        let usage = match (self.cpu, prev.cpu) {
            (Some((t, i)), Some((t0, i0))) if t > t0 && i >= i0 && i - i0 <= t - t0 => {
                (t - t0 - (i - i0)) as f64 / (t - t0) as f64
            }
            _ => -1.,
        };
        (usage, cores)
    }
}

#[no_mangle]
pub extern "C" fn afq_process() -> Process {
    let (rss, peak) = os::memory();
    Process {
        seconds: os::cpu_seconds(),
        rss,
        peak,
    }
}

/// Slow counters are sampled only by the worker and agent heartbeat, never by HTTP polling.
#[no_mangle]
pub extern "C" fn afq_system(sample: bool) -> System {
    static LAST: Mutex<Option<Tick>> = Mutex::new(None);
    let (cpu_utilization, cpu_cores) = if sample {
        let mut last = LAST.lock().unwrap_or_else(|e| e.into_inner());
        let now = Tick::read();
        match *last {
            Some(prev) if now.at.duration_since(prev.at) < Duration::from_millis(50) => (-1., -1.),
            _ => last.replace(now).map_or((-1., -1.), |prev| now.rates(prev)),
        }
    } else {
        (-1., -1.)
    };
    let (cpu_count, memory_free, cpu_limit, memory_limit) = os::limits();
    System {
        cpu_count,
        memory_free,
        cpu_limit,
        memory_limit,
        cpu_cores,
        cpu_utilization,
    }
}

/// # Safety
/// path is null or a NUL-terminated UTF-8 directory name valid for this call.
#[no_mangle]
pub unsafe extern "C" fn afq_free_bytes(path: *const c_char) -> i64 {
    if path.is_null() {
        return -1;
    }
    os::free(unsafe { CStr::from_ptr(path) })
}

#[cfg(windows)]
mod os {
    use std::ffi::{c_void, CStr};
    type Handle = *mut c_void;
    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentProcess() -> Handle;
        fn GetProcessTimes(
            p: Handle,
            start: *mut u64,
            end: *mut u64,
            kernel: *mut u64,
            user: *mut u64,
        ) -> i32;
        fn GetSystemTimes(idle: *mut u64, kernel: *mut u64, user: *mut u64) -> i32;
        fn GetActiveProcessorCount(group: u16) -> u32;
        fn GlobalMemoryStatusEx(status: *mut Memory) -> i32;
        fn GetDiskFreeSpaceExW(
            path: *const u16,
            available: *mut u64,
            total: *mut u64,
            free: *mut u64,
        ) -> i32;
    }
    #[link(name = "psapi")]
    extern "system" {
        fn GetProcessMemoryInfo(p: Handle, counters: *mut Counters, size: u32) -> i32;
    }
    #[repr(C)]
    #[derive(Default)]
    struct Counters {
        size: u32,
        faults: u32,
        peak: usize,
        rss: usize,
        other: [usize; 6],
    }
    #[repr(C)]
    #[derive(Default)]
    struct Memory {
        size: u32,
        load: u32,
        total: u64,
        free: u64,
        other: [u64; 5],
    }

    pub fn memory() -> (i64, i64) {
        let mut c = Counters {
            size: size_of::<Counters>() as u32,
            ..Default::default()
        };
        if unsafe { GetProcessMemoryInfo(GetCurrentProcess(), &mut c, c.size) } != 0 {
            (c.rss as i64, c.peak as i64)
        } else {
            (-1, -1)
        }
    }
    pub fn cpu_seconds() -> f64 {
        let (mut a, mut b, mut k, mut u) = (0, 0, 0, 0);
        if unsafe { GetProcessTimes(GetCurrentProcess(), &mut a, &mut b, &mut k, &mut u) } != 0 {
            (k as f64 + u as f64) / 1e7
        } else {
            -1.
        }
    }
    pub fn cpu_ticks() -> Option<(u64, u64)> {
        let (mut idle, mut k, mut u) = (0, 0, 0);
        (unsafe { GetSystemTimes(&mut idle, &mut k, &mut u) } != 0)
            .then_some((k.checked_add(u)?, idle))
    }
    pub fn limits() -> (i64, i64, f64, i64) {
        let mut m = Memory {
            size: size_of::<Memory>() as u32,
            ..Default::default()
        };
        let free = if unsafe { GlobalMemoryStatusEx(&mut m) } != 0 {
            m.free as i64
        } else {
            -1
        };
        (
            unsafe { GetActiveProcessorCount(0xffff) } as i64,
            free,
            -1.,
            -1,
        )
    }
    pub fn free(path: &CStr) -> i64 {
        let Ok(s) = path.to_str() else { return -1 };
        let w: Vec<_> = s.encode_utf16().chain([0]).collect();
        let mut bytes = 0;
        if unsafe {
            GetDiskFreeSpaceExW(
                w.as_ptr(),
                &mut bytes,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
            )
        } != 0
        {
            bytes as i64
        } else {
            -1
        }
    }
}

#[cfg(target_os = "linux")]
mod os {
    use std::ffi::{c_char, CStr};
    use std::fs::read_to_string;
    // Linux LP64 statvfs (the supported Debian container ABI).
    #[repr(C)]
    #[derive(Default)]
    struct Fs {
        block: u64,
        fragment: u64,
        blocks: u64,
        free: u64,
        available: u64,
        files: [u64; 3],
        id: u64,
        flags: u64,
        name_max: u64,
        spare: [i32; 6],
    }
    #[repr(C)]
    #[derive(Default)]
    struct Timespec {
        seconds: i64,
        nanos: i64,
    }
    extern "C" {
        fn statvfs(path: *const c_char, buf: *mut Fs) -> i32;
        fn clock_gettime(id: i32, ts: *mut Timespec) -> i32;
        fn get_nprocs() -> i32;
    }
    fn kib(text: &str, key: &str) -> i64 {
        text.lines()
            .find_map(|s| s.strip_prefix(key))
            .and_then(|s| {
                s.split_whitespace()
                    .next()?
                    .parse::<i64>()
                    .ok()?
                    .checked_mul(1024)
            })
            .unwrap_or(-1)
    }
    pub fn memory() -> (i64, i64) {
        let s = read_to_string("/proc/self/status").unwrap_or_default();
        (kib(&s, "VmRSS:"), kib(&s, "VmHWM:"))
    }
    pub fn cpu_seconds() -> f64 {
        let mut t = Timespec::default();
        if unsafe { clock_gettime(2, &mut t) } == 0 {
            // CLOCK_PROCESS_CPUTIME_ID
            t.seconds as f64 + t.nanos as f64 / 1e9
        } else {
            -1.
        }
    }
    pub fn cpu_ticks() -> Option<(u64, u64)> {
        let s = read_to_string("/proc/stat").ok()?;
        // guest and guest_nice are already included in user and nice.
        let fields: Vec<_> = s
            .lines()
            .next()?
            .strip_prefix("cpu ")?
            .split_whitespace()
            .take(8)
            .map(str::parse::<u64>)
            .collect::<Result<_, _>>()
            .ok()?;
        let idle = fields.get(3)?.checked_add(*fields.get(4)?)?;
        Some((fields.into_iter().try_fold(0u64, u64::checked_add)?, idle))
    }
    fn quota(text: &str) -> Option<f64> {
        let mut parts = text.split_whitespace();
        let n = parts.next()?.parse::<u64>().ok()?;
        let d = parts.next()?.parse::<u64>().ok()?;
        (n > 0 && d > 0).then_some(n as f64 / d as f64)
    }
    pub fn limits() -> (i64, i64, f64, i64) {
        let cpu = read_to_string("/sys/fs/cgroup/cpu.max")
            .ok()
            .and_then(|s| quota(&s))
            .unwrap_or(-1.);
        let mem = read_to_string("/sys/fs/cgroup/memory.max")
            .ok()
            .and_then(|s| s.trim().parse().ok())
            .unwrap_or(-1);
        let free = kib(
            &read_to_string("/proc/meminfo").unwrap_or_default(),
            "MemAvailable:",
        );
        (unsafe { get_nprocs() } as i64, free, cpu, mem)
    }
    pub fn free(path: &CStr) -> i64 {
        let mut data = Fs::default();
        if unsafe { statvfs(path.as_ptr(), &mut data) } != 0 {
            return -1;
        }
        data.available
            .checked_mul(data.fragment)
            .and_then(|n| n.try_into().ok())
            .unwrap_or(-1)
    }
    #[test]
    fn limits_and_unbounded() {
        assert_eq!(quota("125000 100000\n"), Some(1.25));
        assert_eq!(quota("max 100000"), None);
        assert_eq!(quota("10000 0"), None);
        assert_eq!(kib("VmRSS: 123 kB", "VmRSS:"), 123 * 1024);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn raw_counters_and_missing_path() {
        let p = afq_process();
        assert!(p.seconds >= 0. && p.peak > 0 && p.rss > 0);
        let s = afq_system(false);
        assert!(s.cpu_count > 0 && s.memory_free > 0 && s.cpu_utilization < 0.);
        assert!(os::free(c".") >= 0);
        assert_eq!(os::free(c"./afq_nonexistent_directory_for_sample"), -1);
    }
    #[test]
    fn distinguish_idle_unknown_and_parallel() {
        let prev = Tick {
            at: Instant::now(),
            process: 3.,
            cpu: Some((100, 50)),
        };
        let next = Tick {
            at: prev.at + Duration::from_secs(1),
            process: 5.,
            cpu: Some((200, 125)),
        };
        assert_eq!(next.rates(prev), (0.25, 2.));
        assert_eq!(prev.rates(prev), (-1., -1.));
        assert_eq!(prev.rates(next), (-1., -1.));
        let idle = Tick {
            cpu: Some((200, 150)),
            process: 3.,
            ..next
        };
        assert_eq!(idle.rates(prev), (0., 0.));
    }
}
