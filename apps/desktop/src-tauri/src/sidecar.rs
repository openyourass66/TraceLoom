use serde::{Deserialize, Serialize};
use std::fmt::Write as _;
use std::io::{BufRead, BufReader, Read, Write};
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{mpsc, Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const POLL_INTERVAL: Duration = Duration::from_millis(100);
const STARTUP_TIMEOUT: Duration = Duration::from_secs(12);
const SHUTDOWN_TIMEOUT: Duration = Duration::from_secs(4);

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum BackendStatus {
    Starting,
    Ready,
    Failed,
    Stopped,
}

pub struct Sidecar {
    status: Arc<Mutex<BackendStatus>>,
    worker: Mutex<Option<Worker>>,
}

struct Worker {
    shutdown: mpsc::Sender<()>,
    handle: JoinHandle<()>,
}

impl Sidecar {
    pub fn start(executable: PathBuf, data_dir: PathBuf) -> Self {
        let status = Arc::new(Mutex::new(BackendStatus::Starting));
        let worker_status = Arc::clone(&status);
        let (shutdown, receiver) = mpsc::channel();

        let handle = thread::spawn(move || {
            let final_status = match supervise(executable, data_dir, &worker_status, &receiver) {
                Ok(()) => BackendStatus::Stopped,
                Err(()) => BackendStatus::Failed,
            };
            *worker_status.lock().expect("sidecar status") = final_status;
        });

        Self {
            status,
            worker: Mutex::new(Some(Worker { shutdown, handle })),
        }
    }

    pub fn status(&self) -> BackendStatus {
        *self.status.lock().expect("sidecar status")
    }

    pub fn stop(&self) {
        let worker = self.worker.lock().expect("sidecar worker").take();
        if let Some(worker) = worker {
            let _ = worker.shutdown.send(());
            let _ = worker.handle.join();
        }
    }
}

struct ChildProcess(Child);

impl Drop for ChildProcess {
    fn drop(&mut self) {
        if let Some(mut input) = self.0.stdin.take() {
            let _ = input.write_all(b"stop\n");
        }

        let deadline = Instant::now() + SHUTDOWN_TIMEOUT;
        while Instant::now() < deadline {
            match self.0.try_wait() {
                Ok(Some(_)) => return,
                Ok(None) => thread::sleep(POLL_INTERVAL),
                Err(_) => break,
            }
        }
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

#[derive(Deserialize)]
struct ReadyMessage {
    event: String,
    protocol: u16,
    port: u16,
}

fn supervise(
    executable: PathBuf,
    data_dir: PathBuf,
    status: &Mutex<BackendStatus>,
    shutdown: &mpsc::Receiver<()>,
) -> Result<(), ()> {
    let mut secret = [0u8; 32];
    getrandom::fill(&mut secret).map_err(|_| ())?;
    let mut token = String::with_capacity(64);
    for byte in secret {
        write!(token, "{byte:02x}").map_err(|_| ())?;
    }

    let process = Command::new(executable)
        .arg("--data-dir")
        .arg(data_dir)
        .creation_flags(CREATE_NO_WINDOW)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| ())?;
    let mut process = ChildProcess(process);
    let stdout = process.0.stdout.take().ok_or(())?;
    let (ready_tx, ready_rx) = mpsc::channel();
    thread::spawn(move || {
        let _ = ready_tx.send(read_ready(stdout));
    });
    let stdin = process.0.stdin.as_mut().ok_or(())?;
    writeln!(stdin, "{token}").map_err(|_| ())?;

    let deadline = Instant::now() + STARTUP_TIMEOUT;
    let port = loop {
        match ready_rx.recv_timeout(POLL_INTERVAL) {
            Ok(Ok(port)) => break port,
            Err(mpsc::RecvTimeoutError::Timeout) if Instant::now() < deadline => {}
            _ => return Err(()),
        }
        if !matches!(shutdown.try_recv(), Err(mpsc::TryRecvError::Empty)) {
            return Ok(());
        }
    };

    verify_health(port, &token)?;
    *status.lock().expect("sidecar status") = BackendStatus::Ready;

    while matches!(
        shutdown.recv_timeout(POLL_INTERVAL),
        Err(mpsc::RecvTimeoutError::Timeout)
    ) {
        if process.0.try_wait().map_err(|_| ())?.is_some() {
            break;
        }
    }
    Ok(())
}

fn read_ready(stdout: impl Read) -> Result<u16, ()> {
    let mut line = String::new();
    BufReader::new(stdout.take(512))
        .read_line(&mut line)
        .map_err(|_| ())?;
    if !line.ends_with('\n') {
        return Err(());
    }
    let message: ReadyMessage = serde_json::from_str(&line).map_err(|_| ())?;
    if message.event == "ready" && message.protocol == 1 && message.port != 0 {
        Ok(message.port)
    } else {
        Err(())
    }
}

#[derive(Deserialize)]
struct HealthMessage {
    status: String,
}

fn verify_health(port: u16, token: &str) -> Result<(), ()> {
    let client = reqwest::blocking::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(2))
        .build()
        .map_err(|_| ())?;
    let response = client
        .get(format!("http://127.0.0.1:{port}/health"))
        .bearer_auth(token)
        .send()
        .map_err(|_| ())?;
    if !response.status().is_success() {
        return Err(());
    }
    let health: HealthMessage = serde_json::from_reader(response.take(512)).map_err(|_| ())?;
    if health.status == "ready" {
        Ok(())
    } else {
        Err(())
    }
}

#[cfg(test)]
mod tests {
    use super::read_ready;

    #[test]
    fn validates_the_sidecar_ready_record() {
        let ready = b"{\"event\":\"ready\",\"protocol\":1,\"port\":49152}\n";
        assert_eq!(read_ready(ready.as_slice()), Ok(49152));

        for invalid in [
            "{\"event\":\"ready\",\"protocol\":1,\"port\":49152}",
            "{\"event\":\"ready\",\"protocol\":2,\"port\":49152}\n",
            "{\"event\":\"ready\",\"protocol\":1,\"port\":0}\n",
            "{\"event\":\"stopped\",\"protocol\":1,\"port\":49152}\n",
        ] {
            assert_eq!(read_ready(invalid.as_bytes()), Err(()));
        }
    }
}
