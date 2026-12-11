//! When a failed core is started again, and when the shell gives up.

use std::time::Duration;

const MAX_RESTARTS: u32 = 5;
/// A core that stayed ready this long gets a fresh set of restarts.
const STABLE_AFTER: Duration = Duration::from_secs(600);

#[derive(Debug, Default)]
pub struct RestartPolicy {
    attempt: u32,
}

impl RestartPolicy {
    /// Records one failure of a core that had been ready for `ready_for`. Returns how long
    /// to wait before starting it again, or `None` to give up.
    pub fn on_failure(&mut self, ready_for: Option<Duration>) -> Option<Duration> {
        if ready_for.is_some_and(|ready| ready >= STABLE_AFTER) {
            self.attempt = 0;
        }
        if self.attempt >= MAX_RESTARTS {
            return None;
        }
        self.attempt += 1;
        Some(Duration::from_secs(1 << self.attempt.min(4)))
    }

    /// Which restart in a row the last delay was for.
    pub fn attempt(&self) -> u32 {
        self.attempt
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn secs(s: u64) -> Duration {
        Duration::from_secs(s)
    }

    #[test]
    fn five_restarts_then_gives_up() {
        let mut p = RestartPolicy::default();
        let delays: Vec<_> = (0..6).map(|_| p.on_failure(None)).collect();
        assert_eq!(
            delays,
            [
                Some(secs(2)),
                Some(secs(4)),
                Some(secs(8)),
                Some(secs(16)),
                Some(secs(16)),
                None
            ]
        );
        assert_eq!(p.attempt(), 5);
    }

    #[test]
    fn ten_minutes_ready_resets() {
        let mut p = RestartPolicy::default();
        for _ in 0..5 {
            p.on_failure(None);
        }
        assert_eq!(p.on_failure(Some(secs(600))), Some(secs(2)));
        assert_eq!(p.attempt(), 1);
    }

    #[test]
    fn shorter_ready_does_not_reset() {
        let mut p = RestartPolicy::default();
        for _ in 0..5 {
            p.on_failure(None);
        }
        assert_eq!(p.on_failure(Some(secs(599))), None);
    }
}
