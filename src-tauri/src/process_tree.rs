//! A child process together with everything it starts: a job object on Windows, a process
//! group elsewhere.
//!
//! `tauri-plugin-shell` can only close a child's stdin by giving up the child, and the core
//! is asked to shut down by closing its stdin, so the core is spawned here instead.

use std::io::{self, BufRead, BufReader, Read};
use std::process::{ChildStdin, Command};
use std::thread::{self, JoinHandle};

use tokio::sync::mpsc;

#[derive(Debug)]
pub enum CoreEvent {
    /// One line of output, with its newline if it had one.
    Stdout(Vec<u8>),
    Stderr(Vec<u8>),
    Error(String),
    /// Always last: sent once every process holding the output has gone.
    Exited {
        code: Option<i32>,
        signal: Option<i32>,
    },
}

/// Dropping it kills the child and everything the child started.
pub struct ProcessTree {
    stdin: Option<ChildStdin>,
    group: Group,
}

impl ProcessTree {
    pub fn close_stdin(&mut self) {
        self.stdin = None;
    }

    #[cfg(test)]
    fn write_line(&mut self, line: &str) {
        use std::io::Write;
        let stdin = self.stdin.as_mut().expect("an open stdin");
        writeln!(stdin, "{line}").expect("write");
    }
}

impl Drop for ProcessTree {
    fn drop(&mut self) {
        if let Err(e) = self.group.kill() {
            log::warn!("could not kill the core: {e}");
        }
    }
}

/// Spawns `command`, whose stdin, stdout and stderr must be piped.
pub fn spawn(mut command: Command) -> io::Result<(mpsc::Receiver<CoreEvent>, ProcessTree)> {
    Group::prepare(&mut command);
    let mut child = command.spawn()?;
    let group = match Group::adopt(&child) {
        Ok(group) => group,
        Err(e) => {
            let _ = child.kill();
            let _ = child.wait();
            return Err(e);
        }
    };
    let (tx, rx) = mpsc::channel(64);
    let stdin = child.stdin.take();
    let readers = [
        child
            .stdout
            .take()
            .map(|out| read_lines(out, tx.clone(), CoreEvent::Stdout)),
        child
            .stderr
            .take()
            .map(|err| read_lines(err, tx.clone(), CoreEvent::Stderr)),
    ];
    thread::spawn(move || {
        // The readers first, so that `Exited` follows all the output.
        for reader in readers.into_iter().flatten() {
            let _ = reader.join();
        }
        let event = match child.wait() {
            Ok(status) => CoreEvent::Exited {
                code: status.code(),
                signal: signal_of(status),
            },
            Err(e) => CoreEvent::Error(e.to_string()),
        };
        let _ = tx.blocking_send(event);
    });
    Ok((rx, ProcessTree { stdin, group }))
}

fn read_lines(
    pipe: impl Read + Send + 'static,
    tx: mpsc::Sender<CoreEvent>,
    event: fn(Vec<u8>) -> CoreEvent,
) -> JoinHandle<()> {
    thread::spawn(move || {
        let mut pipe = BufReader::new(pipe);
        loop {
            let mut line = Vec::new();
            match pipe.read_until(b'\n', &mut line) {
                Ok(0) => break,
                Ok(_) => {
                    // With nobody listening the pipe is still read, so the child is
                    // never blocked by a full one.
                    let _ = tx.blocking_send(event(line));
                }
                Err(e) => {
                    let _ = tx.blocking_send(CoreEvent::Error(e.to_string()));
                    break;
                }
            }
        }
    })
}

#[cfg(unix)]
fn signal_of(status: std::process::ExitStatus) -> Option<i32> {
    std::os::unix::process::ExitStatusExt::signal(&status)
}

#[cfg(windows)]
fn signal_of(_status: std::process::ExitStatus) -> Option<i32> {
    None
}

#[cfg(unix)]
struct Group(libc::pid_t);

#[cfg(unix)]
impl Group {
    fn prepare(command: &mut Command) {
        std::os::unix::process::CommandExt::process_group(command, 0);
    }

    fn adopt(child: &std::process::Child) -> io::Result<Self> {
        libc::pid_t::try_from(child.id())
            .map(Self)
            .map_err(io::Error::other)
    }

    fn kill(&self) -> io::Result<()> {
        // SAFETY: no memory is passed. The group id cannot be reused while the group has
        // members.
        if unsafe { libc::killpg(self.0, libc::SIGKILL) } != 0 {
            let error = io::Error::last_os_error();
            // ESRCH: every process in the group has already ended.
            if error.raw_os_error() != Some(libc::ESRCH) {
                return Err(error);
            }
        }
        Ok(())
    }
}

#[cfg(windows)]
use windows_job::Group;

/// Adapted from `tauri-plugin-shell`'s job object (Apache-2.0 OR MIT). Closing the job
/// leaves its processes running, so a core outlives a crashed shell long enough to see its
/// stdin close and shut down.
#[cfg(windows)]
mod windows_job {
    use std::io;
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use std::os::windows::process::CommandExt;
    use std::process::{Child, Command};
    use std::ptr;

    use windows_sys::Win32::Foundation::INVALID_HANDLE_VALUE;
    use windows_sys::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, TH32CS_SNAPTHREAD, THREADENTRY32, Thread32First, Thread32Next,
    };
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, TerminateJobObject,
    };
    use windows_sys::Win32::System::Threading::{
        CREATE_NO_WINDOW, CREATE_SUSPENDED, OpenThread, ResumeThread, THREAD_SUSPEND_RESUME,
    };

    pub struct Group(OwnedHandle);

    impl Group {
        /// The child starts suspended, so it starts nothing before it is in the job.
        pub fn prepare(command: &mut Command) {
            command.creation_flags(CREATE_NO_WINDOW | CREATE_SUSPENDED);
        }

        pub fn adopt(child: &Child) -> io::Result<Self> {
            // SAFETY: null attributes and name are allowed.
            let job = unsafe { CreateJobObjectW(ptr::null(), ptr::null()) };
            if job.is_null() {
                return Err(io::Error::last_os_error());
            }
            // SAFETY: a new handle that nothing else owns.
            let job = unsafe { OwnedHandle::from_raw_handle(job) };
            // SAFETY: both handles are open for the whole call.
            if unsafe { AssignProcessToJobObject(job.as_raw_handle(), child.as_raw_handle()) } == 0 {
                return Err(io::Error::last_os_error());
            }
            resume(child.id())?;
            Ok(Self(job))
        }

        pub fn kill(&self) -> io::Result<()> {
            // SAFETY: the handle is open while `self` lives.
            if unsafe { TerminateJobObject(self.0.as_raw_handle(), 1) } == 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        }
    }

    /// `std` closes the main thread's handle, so a suspended child can only be resumed by
    /// looking its threads up again.
    fn resume(pid: u32) -> io::Result<()> {
        // SAFETY: no memory is passed.
        let snapshot = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0) };
        if snapshot == INVALID_HANDLE_VALUE {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: a new handle that nothing else owns.
        let snapshot = unsafe { OwnedHandle::from_raw_handle(snapshot) };
        let mut entry = THREADENTRY32 {
            dwSize: size_of::<THREADENTRY32>() as u32,
            ..Default::default()
        };
        // SAFETY: `entry` is writable and carries its size.
        let mut found = unsafe { Thread32First(snapshot.as_raw_handle(), &mut entry) } != 0;
        while found {
            if entry.th32OwnerProcessID == pid {
                // SAFETY: no memory is passed.
                let thread = unsafe { OpenThread(THREAD_SUSPEND_RESUME, 0, entry.th32ThreadID) };
                if thread.is_null() {
                    return Err(io::Error::last_os_error());
                }
                // SAFETY: a new handle that nothing else owns.
                let thread = unsafe { OwnedHandle::from_raw_handle(thread) };
                // SAFETY: the handle is open and may resume the thread.
                if unsafe { ResumeThread(thread.as_raw_handle()) } == u32::MAX {
                    return Err(io::Error::last_os_error());
                }
            }
            // SAFETY: as for `Thread32First`.
            found = unsafe { Thread32Next(snapshot.as_raw_handle(), &mut entry) } != 0;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use std::process::{Command, Stdio};
    use std::time::Duration;

    use tokio::time::timeout;

    use super::*;

    fn piped(program: &str, args: &[&str]) -> Command {
        let mut command = Command::new(program);
        command
            .args(args)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        command
    }

    /// Every event until the output has closed and the child has been waited for.
    async fn all_events(events: &mut mpsc::Receiver<CoreEvent>) -> Vec<CoreEvent> {
        let collect = async {
            let mut seen = Vec::new();
            while let Some(event) = events.recv().await {
                seen.push(event);
            }
            seen
        };
        timeout(Duration::from_secs(10), collect)
            .await
            .expect("the processes did not end")
    }

    fn exit_code(events: &[CoreEvent]) -> Option<i32> {
        match events.last() {
            Some(CoreEvent::Exited { code, .. }) => *code,
            other => panic!("no exit: {other:?}"),
        }
    }

    #[tokio::test]
    async fn closing_stdin_lets_a_reading_child_end_by_itself() {
        // Both copy stdin to stdout and end when it closes.
        let program = if cfg!(windows) { "sort" } else { "cat" };
        let (mut events, mut tree) = spawn(piped(program, &[])).expect("spawn");
        tree.write_line("hello");
        tree.close_stdin();
        let seen = all_events(&mut events).await;
        assert!(
            seen.iter()
                .any(|e| matches!(e, CoreEvent::Stdout(line) if line.starts_with(b"hello"))),
            "{seen:?}"
        );
        assert_eq!(exit_code(&seen), Some(0));
    }

    #[tokio::test]
    async fn dropping_it_kills_the_grandchild_too() {
        // The grandchild ignores stdin and holds the output open for as long as it lives.
        let signal = format!("MeetScribeTest{}", std::process::id());
        let command = if cfg!(windows) {
            piped("cmd", &["/C", "waitfor", "/T", "60", &signal])
        } else {
            piped("sh", &["-c", "sleep 60 & wait"])
        };
        let (mut events, tree) = spawn(command).expect("spawn");
        tokio::time::sleep(Duration::from_millis(500)).await;
        // Still running, and not just because nothing has been read yet.
        assert!(matches!(events.try_recv(), Err(mpsc::error::TryRecvError::Empty)));
        drop(tree);
        all_events(&mut events).await;
    }
}
