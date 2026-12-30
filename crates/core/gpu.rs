//! NVML is optional and independent of the training framework and CUDA runtime.
use std::ffi::{c_char, c_void, CStr};
use std::ptr::null_mut;
use std::sync::OnceLock;

#[repr(C)]
pub struct Gpu {
    utilization: f64,
    free: i64,
    total: i64,
    name: [c_char; 96],
}
impl Default for Gpu {
    fn default() -> Self {
        Self {
            utilization: -1.,
            free: -1,
            total: -1,
            name: [0; 96],
        }
    }
}

#[cfg(target_os = "linux")]
mod loader {
    use super::*;
    #[link(name = "dl")]
    extern "C" {
        fn dlopen(name: *const c_char, flags: i32) -> *mut c_void;
        fn dlsym(handle: *mut c_void, name: *const c_char) -> *mut c_void;
    }
    pub fn open() -> *mut c_void {
        unsafe { dlopen(c"libnvidia-ml.so.1".as_ptr(), 2) }
    }
    pub unsafe fn symbol(h: *mut c_void, name: &CStr) -> *mut c_void {
        unsafe { dlsym(h, name.as_ptr()) }
    }
}

#[cfg(windows)]
mod loader {
    use super::*;
    #[link(name = "kernel32")]
    extern "system" {
        fn LoadLibraryExA(name: *const c_char, file: *mut c_void, flags: u32) -> *mut c_void;
        fn GetProcAddress(handle: *mut c_void, name: *const c_char) -> *mut c_void;
    }
    pub fn open() -> *mut c_void {
        // LOAD_LIBRARY_SEARCH_SYSTEM32, never load a driver from the working directory.
        unsafe { LoadLibraryExA(c"nvml.dll".as_ptr(), null_mut(), 0x800) }
    }
    pub unsafe fn symbol(h: *mut c_void, name: &CStr) -> *mut c_void {
        unsafe { GetProcAddress(h, name.as_ptr()) }
    }
}

type Device = *mut c_void;
type Init = unsafe extern "C" fn() -> i32;
type Count = unsafe extern "C" fn(*mut u32) -> i32;
type Index = unsafe extern "C" fn(u32, *mut Device) -> i32;
type Uuid = unsafe extern "C" fn(*const c_char, *mut Device) -> i32;
type Rates = unsafe extern "C" fn(Device, *mut Utilization) -> i32;
type Memory = unsafe extern "C" fn(Device, *mut Info) -> i32;
type Temperature = unsafe extern "C" fn(Device, u32, *mut u32) -> i32;
type Power = unsafe extern "C" fn(Device, *mut u32) -> i32;
type Name = unsafe extern "C" fn(Device, *mut c_char, u32) -> i32;
#[repr(C)]
#[derive(Default)]
struct Utilization {
    gpu: u32,
    memory: u32,
}
#[repr(C)]
#[derive(Default)]
struct Info {
    total: u64,
    free: u64,
    used: u64,
}

struct Nvml {
    init: Init,
    shutdown: Init,
    count: Count,
    index: Index,
    uuid: Uuid,
    rates: Rates,
    memory: Memory,
    name: Name,
    temperature: Option<Temperature>,
    power: Option<Power>,
}

impl Nvml {
    fn load() -> Option<Self> {
        // Keep the module loaded for the lifetime of these function pointers.
        let h = loader::open();
        if h.is_null() {
            return None;
        }
        macro_rules! symbol {
            ($name:literal, $ty:ty) => {{
                let addr = unsafe { loader::symbol(h, $name) };
                if addr.is_null() {
                    return None;
                }
                unsafe { std::mem::transmute::<*mut c_void, $ty>(addr) }
            }};
        }
        let temperature = unsafe { loader::symbol(h, c"nvmlDeviceGetTemperature") };
        let power = unsafe { loader::symbol(h, c"nvmlDeviceGetPowerUsage") };
        Some(Self {
            temperature: (!temperature.is_null())
                .then(|| unsafe { std::mem::transmute::<*mut c_void, Temperature>(temperature) }),
            power: (!power.is_null())
                .then(|| unsafe { std::mem::transmute::<*mut c_void, Power>(power) }),
            init: symbol!(c"nvmlInit_v2", Init),
            shutdown: symbol!(c"nvmlShutdown", Init),
            count: symbol!(c"nvmlDeviceGetCount_v2", Count),
            index: symbol!(c"nvmlDeviceGetHandleByIndex_v2", Index),
            uuid: symbol!(c"nvmlDeviceGetHandleByUUID", Uuid),
            rates: symbol!(c"nvmlDeviceGetUtilizationRates", Rates),
            memory: symbol!(c"nvmlDeviceGetMemoryInfo", Memory),
            name: symbol!(c"nvmlDeviceGetName", Name),
        })
    }

    fn read(&self, uuid: Option<&CStr>) -> Gpu {
        let mut out = Gpu::default();
        let mut d = null_mut();
        // No UUID means the host monitor's first adapter. Empty UUID means a
        // training device whose identity was unavailable: only accept a single GPU.
        unsafe {
            let rc = match uuid {
                Some(id) if !id.is_empty() => (self.uuid)(id.as_ptr(), &mut d),
                id => {
                    let mut n = 0;
                    if id.is_some() && ((self.count)(&mut n) != 0 || n != 1) {
                        return out;
                    }
                    (self.index)(0, &mut d)
                }
            };
            if rc != 0 || d.is_null() {
                return out;
            }
            let mut u = Utilization::default();
            let mut m = Info::default();
            out.utilization = fraction((self.rates)(d, &mut u), u.gpu);
            if (self.memory)(d, &mut m) == 0
                && m.total > 0
                && m.free <= m.total
                && m.total <= i64::MAX as u64
            {
                out.free = m.free as i64;
                out.total = m.total as i64;
            }
            let mut name = [0; 96];
            if (self.name)(d, name.as_mut_ptr(), name.len() as u32) == 0 {
                name[95] = 0;
                out.name = name;
            }
        }
        out
    }
}

/// Additional adapter counters, preserving the existing GPU ABI.
#[no_mangle]
pub extern "C" fn afq_adapter_counter(index: u32) -> i64 {
    static NVML: OnceLock<Option<Nvml>> = OnceLock::new();
    let Some(n) = NVML.get_or_init(Nvml::load) else {
        return -1;
    };
    unsafe {
        if (n.init)() != 0 {
            return -1;
        }
        let mut d = null_mut();
        let mut value = 0;
        let mut count = 0;
        let result = if (n.count)(&mut count) == 0 && count == 1 && (n.index)(0, &mut d) == 0 && !d.is_null() {
            match index {
                0 => n.temperature.map(|f| f(d, 0, &mut value)),
                1 => n.power.map(|f| f(d, &mut value)),
                _ => None,
            }
        } else {
            None
        };
        (n.shutdown)();
        if result == Some(0) {
            i64::from(value)
        } else {
            -1
        }
    }
}

fn fraction(rc: i32, percent: u32) -> f64 {
    if rc == 0 && percent <= 100 {
        f64::from(percent) / 100.
    } else {
        -1.
    }
}

/// # Safety
/// uuid must be null or a NUL-terminated string valid for the duration of the call.
#[no_mangle]
pub unsafe extern "C" fn afq_gpu(uuid: *const c_char) -> Gpu {
    static NVML: OnceLock<Option<Nvml>> = OnceLock::new();
    let Some(n) = NVML.get_or_init(Nvml::load) else {
        return Gpu::default();
    };
    let id = (!uuid.is_null()).then(|| unsafe { CStr::from_ptr(uuid) });
    if unsafe { (n.init)() } != 0 {
        return Gpu::default();
    }
    let gpu = n.read(id);
    unsafe {
        (n.shutdown)();
    }
    gpu
}

// The CUDA caching allocator is private to PyTorch. NVML cannot report its
// high-water mark. Query the allocator through the host CPython stable ABI,
// without linking the core, Windows bridge or CPU builds to libtorch/libpython.
#[repr(C)]
pub struct AllocatorApi {
    call: unsafe extern "C" fn(*mut c_void) -> *mut c_void,
    item: unsafe extern "C" fn(*mut c_void, *const c_char) -> *mut c_void,
    integer: unsafe extern "C" fn(*mut c_void) -> i64,
    release: unsafe extern "C" fn(*mut c_void),
}

/// # Safety
/// The caller holds the GIL, supplies CPython's CallNoArgs, Mapping_GetItemString,
/// Long_AsLongLong and DecRef and keeps the CUDA memory_stats callable alive.
#[no_mangle]
pub unsafe extern "C" fn afq_allocated_bytes(
    api: &AllocatorApi,
    stats: *mut c_void,
    peak: bool,
) -> i64 {
    let key = if peak {
        c"allocated_bytes.all.peak"
    } else {
        c"allocated_bytes.all.current"
    };
    unsafe {
        let map = (api.call)(stats);
        if map.is_null() {
            return -1;
        }
        let value = (api.item)(map, key.as_ptr());
        (api.release)(map);
        if value.is_null() {
            return -1;
        }
        let bytes = (api.integer)(value);
        (api.release)(value);
        bytes
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn idle_and_missing_are_distinct() {
        assert_eq!(fraction(0, 0), 0.);
        assert_eq!(fraction(0, 72), 0.72);
        assert_eq!(fraction(0, 100), 1.);
        assert_eq!(fraction(0, 101), -1.);
        assert_eq!(fraction(3, 0), -1.);
    }
    #[test]
    fn unmapped_gpu_does_not_fall_back_to_another_card() {
        let s = unsafe { afq_gpu(c"GPU-not-a-valid-identifier".as_ptr()) };
        assert!(s.utilization < 0. && s.free < 0 && s.total < 0);
    }
}
