//! Local recovery drafts are encrypted for the current Windows user with DPAPI.
//! Ciphertexts are versioned and domain-separated so they cannot be confused
//! with other protected blobs or silently replaced by plaintext.

use base64::{engine::general_purpose::STANDARD, Engine as _};

const CIPHERTEXT_PREFIX: &str = "zhiji-draft:v1:";

/// Application-specific domain mixed into the DPAPI entropy together with the
/// library key. A draft protected for one library cannot be opened with
/// another library key.
const ENTROPY_DOMAIN: &str = "zhiji:draft:dpapi:v1:";

const FORMAT_UNSUPPORTED: &str = "DRAFT_FORMAT_UNSUPPORTED";

fn entropy(key: &str) -> Vec<u8> {
    let mut value = Vec::with_capacity(ENTROPY_DOMAIN.len() + key.len());
    value.extend_from_slice(ENTROPY_DOMAIN.as_bytes());
    value.extend_from_slice(key.as_bytes());
    value
}

#[tauri::command]
pub fn protect_draft(key: String, text: String) -> Result<String, String> {
    let protected = dpapi_protect(text.as_bytes(), &entropy(&key))?;
    Ok(format!("{CIPHERTEXT_PREFIX}{}", STANDARD.encode(protected)))
}

#[tauri::command]
pub fn unprotect_draft(key: String, text: String) -> Result<String, String> {
    let Some(encoded) = text.strip_prefix(CIPHERTEXT_PREFIX) else {
        return Err(FORMAT_UNSUPPORTED.to_string());
    };
    if encoded.is_empty() {
        return Err(FORMAT_UNSUPPORTED.to_string());
    }
    let ciphertext = STANDARD
        .decode(encoded)
        .map_err(|_| FORMAT_UNSUPPORTED.to_string())?;
    let plaintext = dpapi_unprotect(&ciphertext, &entropy(&key))?;
    String::from_utf8(plaintext).map_err(|_| FORMAT_UNSUPPORTED.to_string())
}

#[cfg(windows)]
fn dpapi_protect(data: &[u8], entropy: &[u8]) -> Result<Vec<u8>, String> {
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Cryptography::{
        CryptProtectData, CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB,
    };

    let input = CRYPT_INTEGER_BLOB {
        cbData: data.len() as u32,
        pbData: data.as_ptr() as *mut u8,
    };
    let entropy = CRYPT_INTEGER_BLOB {
        cbData: entropy.len() as u32,
        pbData: entropy.as_ptr() as *mut u8,
    };
    let mut output = CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: std::ptr::null_mut(),
    };
    let success = unsafe {
        CryptProtectData(
            &input,
            std::ptr::null(),
            &entropy,
            std::ptr::null(),
            std::ptr::null(),
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut output,
        )
    };
    let result = if success == 0 {
        Err("DRAFT_PROTECT_FAILED".to_string())
    } else {
        Ok(copy_blob(&output))
    };
    if !output.pbData.is_null() {
        unsafe {
            LocalFree(output.pbData as *mut core::ffi::c_void);
        }
    }
    result
}

#[cfg(windows)]
fn dpapi_unprotect(data: &[u8], entropy: &[u8]) -> Result<Vec<u8>, String> {
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Cryptography::{
        CryptUnprotectData, CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB,
    };

    let input = CRYPT_INTEGER_BLOB {
        cbData: data.len() as u32,
        pbData: data.as_ptr() as *mut u8,
    };
    let entropy = CRYPT_INTEGER_BLOB {
        cbData: entropy.len() as u32,
        pbData: entropy.as_ptr() as *mut u8,
    };
    let mut output = CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: std::ptr::null_mut(),
    };
    let success = unsafe {
        CryptUnprotectData(
            &input,
            std::ptr::null_mut(),
            &entropy,
            std::ptr::null(),
            std::ptr::null(),
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut output,
        )
    };
    let result = if success == 0 {
        Err("DRAFT_UNPROTECT_FAILED".to_string())
    } else {
        Ok(copy_blob(&output))
    };
    if !output.pbData.is_null() {
        unsafe {
            LocalFree(output.pbData as *mut core::ffi::c_void);
        }
    }
    result
}

#[cfg(windows)]
fn copy_blob(blob: &windows_sys::Win32::Security::Cryptography::CRYPT_INTEGER_BLOB) -> Vec<u8> {
    if blob.pbData.is_null() || blob.cbData == 0 {
        return Vec::new();
    }
    unsafe { std::slice::from_raw_parts(blob.pbData, blob.cbData as usize).to_vec() }
}

#[cfg(not(windows))]
fn dpapi_protect(_data: &[u8], _entropy: &[u8]) -> Result<Vec<u8>, String> {
    Err("DRAFT_CRYPTO_UNAVAILABLE".to_string())
}

#[cfg(not(windows))]
fn dpapi_unprotect(_data: &[u8], _entropy: &[u8]) -> Result<Vec<u8>, String> {
    Err("DRAFT_CRYPTO_UNAVAILABLE".to_string())
}

#[cfg(all(test, windows))]
mod tests {
    use super::{protect_draft, unprotect_draft, CIPHERTEXT_PREFIX};
    use base64::{engine::general_purpose::STANDARD, Engine as _};

    const KEY: &str = "C:/资料库/工作";

    #[test]
    fn round_trips_chinese_text() {
        let text = "中文草稿，今天整理了资料。";
        let protected = protect_draft(KEY.to_string(), text.to_string()).unwrap();
        assert!(protected.starts_with(CIPHERTEXT_PREFIX));
        assert!(!protected.contains(text));
        let restored = unprotect_draft(KEY.to_string(), protected).unwrap();
        assert_eq!(restored, text);
    }

    #[test]
    fn rejects_ciphertext_from_another_library() {
        let protected = protect_draft(KEY.to_string(), "测试草稿".to_string()).unwrap();
        let error = unprotect_draft("C:/资料库/另一个".to_string(), protected).unwrap_err();
        assert_eq!(error, "DRAFT_UNPROTECT_FAILED");
    }

    #[test]
    fn rejects_tampered_ciphertext() {
        let protected = protect_draft(KEY.to_string(), "测试草稿".to_string()).unwrap();
        let encoded = protected.strip_prefix(CIPHERTEXT_PREFIX).unwrap();
        let mut ciphertext = STANDARD.decode(encoded).unwrap();
        let last = ciphertext.len() - 1;
        ciphertext[last] ^= 1;
        let tampered = format!("{CIPHERTEXT_PREFIX}{}", STANDARD.encode(ciphertext));
        assert!(unprotect_draft(KEY.to_string(), tampered).is_err());
    }

    #[test]
    fn rejects_plaintext_and_malformed_prefixes() {
        for value in [
            "明文草稿".to_string(),
            CIPHERTEXT_PREFIX.to_string(),
            format!("{CIPHERTEXT_PREFIX}invalid!"),
            format!("other-blob:v1:{}", STANDARD.encode(b"payload")),
        ] {
            let error = unprotect_draft(KEY.to_string(), value).unwrap_err();
            assert_eq!(error, "DRAFT_FORMAT_UNSUPPORTED");
        }
    }
}
