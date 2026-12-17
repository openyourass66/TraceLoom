use serde::{Deserialize, Serialize};
use std::os::windows::process::CommandExt;
use std::process::Command;

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const REPO_SLUG: &str = "openyourass66/TraceLoom";
const RELEASES_LATEST_URL: &str =
    "https://api.github.com/repos/openyourass66/TraceLoom/releases/latest";
const ALLOWED_URL_PREFIX: &str = "https://github.com/openyourass66/TraceLoom/";
const RELEASES_PAGE_URL: &str = "https://github.com/openyourass66/TraceLoom/releases";
const MAX_NOTES_CHARS: usize = 2000;

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct UpdateCheckResult {
    pub current_version: String,
    pub latest_version: String,
    pub has_update: bool,
    pub title: String,
    pub notes: String,
    pub release_url: String,
    pub download_url: Option<String>,
    pub published_at: Option<String>,
}

#[derive(Debug, Deserialize)]
struct GitHubRelease {
    tag_name: String,
    #[serde(default)]
    name: Option<String>,
    #[serde(default)]
    body: Option<String>,
    #[serde(default)]
    html_url: Option<String>,
    #[serde(default)]
    published_at: Option<String>,
    #[serde(default)]
    draft: bool,
    #[serde(default)]
    prerelease: bool,
    #[serde(default)]
    assets: Vec<GitHubAsset>,
}

#[derive(Debug, Deserialize)]
struct GitHubAsset {
    name: String,
    browser_download_url: String,
}

pub fn current_version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

pub fn parse_semver(raw: &str) -> Option<(u64, u64, u64)> {
    let cleaned = raw.trim().trim_start_matches(['v', 'V']);
    let core = cleaned.split(['-', '+']).next()?;
    let mut parts = core.split('.');
    let major = parts.next()?.parse::<u64>().ok()?;
    let minor = parts.next()?.parse::<u64>().ok()?;
    let patch = parts.next().unwrap_or("0").parse::<u64>().ok()?;
    if parts.next().is_some() {
        return None;
    }
    Some((major, minor, patch))
}

pub fn is_newer_version(current: &str, latest: &str) -> bool {
    match (parse_semver(current), parse_semver(latest)) {
        (Some(cur), Some(lat)) => lat > cur,
        _ => false,
    }
}

pub fn is_allowed_update_url(url: &str) -> bool {
    url.starts_with(ALLOWED_URL_PREFIX)
        && url.len() <= 512
        && url.is_ascii()
        && !url
            .bytes()
            .any(|b| b <= 0x20 || b == 0x7f || matches!(b, b'"' | b'<' | b'>' | b'\\'))
}

fn truncate_chars(text: &str, max_chars: usize) -> String {
    let trimmed = text.trim();
    if trimmed.chars().count() <= max_chars {
        return trimmed.to_string();
    }
    let prefix: String = trimmed.chars().take(max_chars).collect();
    format!("{prefix}…")
}

fn build_result(current: &str, release: GitHubRelease) -> Result<UpdateCheckResult, String> {
    let latest_clean = release
        .tag_name
        .trim()
        .trim_start_matches(['v', 'V'])
        .to_string();
    if parse_semver(&latest_clean).is_none() {
        return Err("UPDATE_RESPONSE_INVALID".to_string());
    }

    let has_update = !release.draft && !release.prerelease && is_newer_version(current, &latest_clean);
    let release_url = release
        .html_url
        .filter(|url| is_allowed_update_url(url))
        .unwrap_or_else(|| RELEASES_PAGE_URL.to_string());

    let download_url = release
        .assets
        .iter()
        .find(|asset| {
            let lower = asset.name.to_ascii_lowercase();
            (lower.ends_with("-setup.exe") || lower.ends_with(".exe") || lower.ends_with(".msi"))
                && is_allowed_update_url(&asset.browser_download_url)
        })
        .map(|asset| asset.browser_download_url.clone());

    let title = release
        .name
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty())
        .unwrap_or_else(|| format!("v{latest_clean}"));

    let notes = release
        .body
        .map(|value| truncate_chars(&value, MAX_NOTES_CHARS))
        .unwrap_or_default();

    Ok(UpdateCheckResult {
        current_version: current.to_string(),
        latest_version: latest_clean,
        has_update,
        title,
        notes,
        release_url,
        download_url,
        published_at: release.published_at,
    })
}

pub fn check_latest_release() -> Result<UpdateCheckResult, String> {
    let current = current_version();
    let user_agent = format!("Zhiji/{current} (+https://github.com/{REPO_SLUG})");
    let output = Command::new("curl.exe")
        .args([
            "--silent",
            "--show-error",
            "--location",
            "--max-time",
            "8",
            "--header",
            "Accept: application/vnd.github+json",
            "--user-agent",
            &user_agent,
            "--write-out",
            "\n%{http_code}",
            RELEASES_LATEST_URL,
        ])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|_| "UPDATE_NETWORK_ERROR".to_string())?;

    if !output.status.success() {
        return Err("UPDATE_NETWORK_ERROR".to_string());
    }

    let raw = String::from_utf8(output.stdout).map_err(|_| "UPDATE_RESPONSE_INVALID".to_string())?;
    let (body, status_str) = raw
        .rsplit_once('\n')
        .ok_or_else(|| "UPDATE_RESPONSE_INVALID".to_string())?;
    let status: u16 = status_str
        .trim()
        .parse()
        .map_err(|_| "UPDATE_RESPONSE_INVALID".to_string())?;

    if status == 404 {
        return Ok(UpdateCheckResult {
            current_version: current.to_string(),
            latest_version: current.to_string(),
            has_update: false,
            title: format!("v{current}"),
            notes: String::new(),
            release_url: RELEASES_PAGE_URL.to_string(),
            download_url: None,
            published_at: None,
        });
    }

    if status == 403 {
        return Err("UPDATE_RATE_LIMITED".to_string());
    }

    if !(200..300).contains(&status) {
        return Err("UPDATE_CHECK_FAILED".to_string());
    }

    let release: GitHubRelease =
        serde_json::from_str(body).map_err(|_| "UPDATE_RESPONSE_INVALID".to_string())?;
    build_result(current, release)
}

pub fn open_release_url(url: &str) -> Result<(), String> {
    if !is_allowed_update_url(url) {
        return Err("UPDATE_URL_INVALID".to_string());
    }
    Command::new("rundll32")
        .args(["url.dll,FileProtocolHandler", url])
        .spawn()
        .map_err(|_| "UPDATE_OPEN_FAILED".to_string())?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compares_semver_versions_correctly() {
        assert!(is_newer_version("0.6.0", "0.6.1"));
        assert!(is_newer_version("0.6.0", "v0.10.0"));
        assert!(is_newer_version("0.6.0", "1.0.0"));
        assert!(!is_newer_version("0.6.0", "0.6.0"));
        assert!(!is_newer_version("0.6.0", "v0.6.0"));
        assert!(!is_newer_version("0.6.1", "0.6.0"));
        assert!(!is_newer_version("0.6.0", "invalid"));
    }

    #[test]
    fn allows_only_traceloom_github_https_urls() {
        assert!(is_allowed_update_url(
            "https://github.com/openyourass66/TraceLoom/releases/tag/v0.7.0"
        ));
        assert!(is_allowed_update_url(
            "https://github.com/openyourass66/TraceLoom/releases/download/v0.7.0/zhiji_0.7.0_x64-setup.exe"
        ));
        assert!(!is_allowed_update_url(
            "http://github.com/openyourass66/TraceLoom/releases"
        ));
        assert!(!is_allowed_update_url("https://example.com/evil.exe"));
        assert!(!is_allowed_update_url("file:///C:/Windows/calc.exe"));
        assert!(!is_allowed_update_url(
            "https://github.com/openyourass66/TraceLoom/releases/tag/v0.7.0 & calc"
        ));
    }

    #[test]
    fn builds_update_result_and_picks_installer_asset() {
        let release = GitHubRelease {
            tag_name: "v0.7.0".to_string(),
            name: Some("知迹 v0.7.0".to_string()),
            body: Some("- 新增事件时间线\n- 优化问答语义召回".to_string()),
            html_url: Some(
                "https://github.com/openyourass66/TraceLoom/releases/tag/v0.7.0".to_string(),
            ),
            published_at: Some("2026-12-20T08:00:00Z".to_string()),
            draft: false,
            prerelease: false,
            assets: vec![
                GitHubAsset {
                    name: "SHA256SUMS.txt".to_string(),
                    browser_download_url: "https://github.com/openyourass66/TraceLoom/releases/download/v0.7.0/SHA256SUMS.txt".to_string(),
                },
                GitHubAsset {
                    name: "知迹_0.7.0_x64-setup.exe".to_string(),
                    browser_download_url: "https://github.com/openyourass66/TraceLoom/releases/download/v0.7.0/zhiji_0.7.0_x64-setup.exe".to_string(),
                },
            ],
        };
        let result = build_result("0.6.0", release).unwrap();
        assert!(result.has_update);
        assert_eq!(result.latest_version, "0.7.0");
        assert_eq!(
            result.download_url.as_deref(),
            Some("https://github.com/openyourass66/TraceLoom/releases/download/v0.7.0/zhiji_0.7.0_x64-setup.exe")
        );
    }
}
