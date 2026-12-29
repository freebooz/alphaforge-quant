//! Independent monotonic clock and supervisor. A hung tick cannot suppress future lease recovery.
use std::{env, process::{Command, Stdio}, thread::sleep, time::{Duration, Instant}};

fn main() {
    let interval = env::var("AFQ_AUTONOMOUS_INTERVAL").ok()
        .and_then(|v| v.parse::<u64>().ok()).unwrap_or(30).clamp(5, 60);
    let mut errors = 0;
    loop {
        let start = Instant::now();
        let mut tick = Command::new("python").args(["-m", "automation.scheduler"])
            .stdin(Stdio::null()).spawn().expect("python scheduler");
        let ok = loop {
            if let Some(status) = tick.try_wait().expect("watchdog") {
                break status.success();
            }
            if start.elapsed().as_secs() >= 150 {
                let _ = tick.kill();
                let _ = tick.wait();
                break false;
            }
            sleep(Duration::from_millis(250));
        };
        errors = if ok { 0 } else { errors + 1 };
        if errors >= 3 {
            std::process::exit(1); // Compose restarts the supervisor, Postgres retains the lease fences.
        }
        sleep(Duration::from_secs(interval).saturating_sub(start.elapsed()));
    }
}
