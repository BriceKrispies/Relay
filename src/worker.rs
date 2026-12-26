//! Each turn runs in a disposable Linux container with no host mounts.
use std::{env, io, process::Stdio};
use tokio::process::Command;
use uuid::Uuid;
pub struct Job(Option<String>);
fn docker() -> std::process::Command {
    let mut cmd = std::process::Command::new("docker");
    cmd.env_remove("CODEX_API_KEY")
        .env_remove("ANTHROPIC_API_KEY");
    cmd
}
fn cleanup(name: &str) -> std::process::Command {
    let mut cmd = docker();
    cmd.args(["kill", name])
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    cmd
}
impl Job {
    pub fn command(provider: &str) -> io::Result<(Self, Command)> {
        let mut cmd = Command::from(docker());
        let name = format!("relay-{}", Uuid::new_v4().simple());
        let image = env::var("RELAY_IMAGE").unwrap_or("relay-worker:1".into());

        if image.starts_with('-') {
            return Err(io::Error::other("Invalid Docker configuration"));
        }
        cmd.args([
            "run",
            "--pull=never",
            "--rm",
            "-i",
            "--init",
            "--name",
            &name,
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--log-driver=none",
            "--pids-limit=256",
            "--memory=2g",
            "--cpus=2",
            "--user",
            "1000:1000",
            "--network",
            "none",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=256m",
            "--tmpfs",
            "/job:rw,nosuid,nodev,uid=1000,gid=1000,mode=0700,size=256m",
            "--workdir=/opt/worker",
            &image,
            "timeout",
            "--kill-after=5",
            "890",
            "node",
            "-e",
            include_str!("../worker/runner.cjs"),
            provider,
        ]);
        Ok((Self(Some(name)), cmd))
    }
    pub fn stopped(&mut self) {
        self.0 = None
    }
}
impl Drop for Job {
    fn drop(&mut self) {
        if let Some(name) = self.0.take() {
            let _ = cleanup(&name).status();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn assert_keyless(command: &std::process::Command) {
        for variable in ["CODEX_API_KEY", "ANTHROPIC_API_KEY"] {
            assert!(
                command
                    .get_envs()
                    .any(|(name, value)| name == variable && value.is_none())
            );
        }
    }
    #[test]
    fn cleanup_is_keyless() {
        let cmd = cleanup("relay-example");
        assert_keyless(&cmd);
        assert!(cmd.get_args().eq(["kill", "relay-example"]));
    }
    #[test]
    fn worker_launch_is_offline_and_keyless() {
        for provider in ["codex", "claude"] {
            let (mut job, cmd) = Job::command(provider).unwrap();
            job.stopped(); // Only inspect the planned process. Nothing was spawned.
            let command = cmd.as_std();
            let args = command
                .get_args()
                .map(|s| s.to_str().unwrap())
                .collect::<Vec<_>>();
            assert!(args.windows(2).any(|w| w == ["--network", "none"]));
            assert!(args.windows(2).any(|w| w == ["--user", "1000:1000"]));
            for flag in [
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--read-only",
                "--pull=never",
            ] {
                assert!(args.contains(&flag));
            }
            assert_keyless(command);
            for flag in [
                "--rm",
                "--init",
                "--log-driver=none",
                "--memory=2g",
                "--cpus=2",
                "--pids-limit=256",
            ] {
                assert!(args.contains(&flag));
            }
            let mounts = args
                .windows(2)
                .filter(|w| w[0] == "--tmpfs")
                .map(|w| w[1])
                .collect::<Vec<_>>();
            assert_eq!(
                mounts,
                [
                    "/tmp:rw,nosuid,nodev,size=256m",
                    "/job:rw,nosuid,nodev,uid=1000,gid=1000,mode=0700,size=256m"
                ]
            );
            for arg in &args {
                assert!(
                    !["--volume", "--mount", "--env", "-v", "-e="]
                        .iter()
                        .any(|flag| arg.starts_with(flag))
                );
            }
            assert_eq!(args.iter().filter(|&&arg| arg == "-e").count(), 1);
            assert!(
                args.windows(5)
                    .any(|w| w == ["timeout", "--kill-after=5", "890", "node", "-e"])
            );
        }
    }
}
