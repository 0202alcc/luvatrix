//! The minimal, validated JNI surface of `libluvatrix_runtime.so`.
//!
//! Bound from Kotlin by `com.luvatrix.app.LuvatrixRuntimeLib` (the shell's
//! `System.loadLibrary("luvatrix_runtime")` entry). Design rules (stage F):
//!
//! - **Minimal:** exactly the operations the Kotlin shell needs — create,
//!   destroy, present one binary-encoded document, retained content-offset
//!   revisions, asset and font bytes in, checksum/adapter/frame readback
//!   out. No reflection, no class lookups, no JVM embedding.
//! - **Validated:** every array argument is length-checked before any
//!   conversion; frame readback demands exactly `width * height * 4`
//!   bytes; asset ids go through the runtime's fail-closed table; handles
//!   are checked against a live registry so a stale or double-destroyed
//!   handle can never reach a dangling pointer.
//! - **Audible:** failures never skip silently — they set the
//!   `nativeLastError` channel (and return false/0/null) so Kotlin logs
//!   the actionable reason.

use std::borrow::Cow;
use std::collections::HashSet;
use std::sync::{Mutex, MutexGuard, OnceLock};

use jni::objects::{JByteArray, JClass, JString};
use jni::sys::{jbyte, jdouble, jint, jlong, jstring};
use jni::JNIEnv;

use crate::{AndroidRuntime, ShellError};

fn handles() -> &'static Mutex<HashSet<usize>> {
    static HANDLES: OnceLock<Mutex<HashSet<usize>>> = OnceLock::new();
    HANDLES.get_or_init(|| Mutex::new(HashSet::new()))
}

fn last_error() -> &'static Mutex<String> {
    static LAST_ERROR: OnceLock<Mutex<String>> = OnceLock::new();
    LAST_ERROR.get_or_init(|| Mutex::new(String::new()))
}

fn record_error(context: &str, error: &ShellError) {
    *last_error().lock().expect("last-error lock") = format!("{context}: {error}");
}

fn record_message(context: &str, message: &str) {
    *last_error().lock().expect("last-error lock") = format!("{context}: {message}");
}

/// Run `body` with the live runtime for `handle`. The registry guard is
/// held for the whole call so a concurrent `nativeDestroy` cannot free
/// the runtime while a JNI call is using it (destroy removes the entry
/// under the same lock before dropping).
fn with_runtime<T>(
    registry: &MutexGuard<'_, HashSet<usize>>,
    handle: jlong,
    context: &str,
    body: impl FnOnce(&AndroidRuntime) -> Result<T, ShellError>,
) -> Option<T> {
    let address = match usize::try_from(handle) {
        Ok(address) if address != 0 => address,
        _ => {
            record_message(context, "runtime handle is null");
            return None;
        }
    };
    if !registry.contains(&address) {
        record_message(context, "runtime handle is not live (destroyed?)");
        return None;
    }
    // SAFETY: the registry guard proves the handle came from
    // `nativeCreate` and is alive for the body's duration; `nativeDestroy`
    // removes the entry under the same lock before dropping the runtime.
    let runtime: &AndroidRuntime = unsafe { &*(address as *const AndroidRuntime) };
    match body(runtime) {
        Ok(value) => Some(value),
        Err(error) => {
            record_error(context, &error);
            None
        }
    }
}

fn payload_bytes(env: &mut JNIEnv, array: &JByteArray, context: &str) -> Option<Vec<u8>> {
    match env.convert_byte_array(array) {
        Ok(bytes) => Some(bytes),
        Err(_) => {
            record_message(context, "payload byte array could not be read");
            None
        }
    }
}

/// Read a Java string into a Rust `String` (modified-UTF-8 handled by the
/// jni crate's conversion).
fn java_to_string(env: &mut JNIEnv, value: &JString, context: &str) -> Option<String> {
    match env.get_string(value) {
        Ok(text) => Some(Cow::from(&text).into_owned()),
        Err(_) => {
            record_message(context, "string argument could not be read");
            None
        }
    }
}

fn java_string(env: &mut JNIEnv, value: &str) -> jstring {
    match env.new_string(value) {
        Ok(text) => text.into_raw(),
        Err(_) => std::ptr::null_mut(),
    }
}

// ---------------------------------------------------------------------------
// com.luvatrix.app.LuvatrixRuntimeLib — external fun surface (Kotlin side)
// ---------------------------------------------------------------------------

#[no_mangle]
pub extern "system" fn Java_com_luvatrix_app_LuvatrixRuntimeLib_nativeCreate(
    _env: JNIEnv,
    _class: JClass,
    width: jint,
    height: jint,
) -> jlong {
    if width <= 0 || height <= 0 {
        record_message("nativeCreate", "width and height must be positive");
        return 0;
    }
    match AndroidRuntime::new(width as u32, height as u32) {
        Ok(runtime) => {
            let address = Box::into_raw(Box::new(runtime)) as usize;
            handles()
                .lock()
                .expect("handle registry lock")
                .insert(address);
            address as jlong
        }
        Err(error) => {
            record_error("nativeCreate", &error);
            0
        }
    }
}

#[no_mangle]
pub extern "system" fn Java_com_luvatrix_app_LuvatrixRuntimeLib_nativeDestroy(
    _env: JNIEnv,
    _class: JClass,
    handle: jlong,
) {
    let address = match usize::try_from(handle) {
        Ok(address) if address != 0 => address,
        _ => return,
    };
    let mut registry = handles().lock().expect("handle registry lock");
    if registry.remove(&address) {
        // SAFETY: the entry was present, so exactly one destroy owns this
        // pointer; no other JNI call can hold a borrow — they all hold the
        // registry lock, and we hold it now.
        drop(unsafe { Box::from_raw(address as *mut AndroidRuntime) });
    }
}

#[no_mangle]
pub extern "system" fn Java_com_luvatrix_app_LuvatrixRuntimeLib_nativePresentDocument(
    mut env: JNIEnv,
    _class: JClass,
    handle: jlong,
    payload: JByteArray,
) -> u8 {
    let Some(bytes) = payload_bytes(&mut env, &payload, "nativePresentDocument") else {
        return 0;
    };
    let registry = handles().lock().expect("handle registry lock");
    with_runtime(&registry, handle, "nativePresentDocument", |runtime| {
        runtime.present_document_binary(&bytes)
    })
    .map(|_| 1)
    .unwrap_or(0)
}

#[no_mangle]
pub extern "system" fn Java_com_luvatrix_app_LuvatrixRuntimeLib_nativeSetContentOffset(
    _env: JNIEnv,
    _class: JClass,
    handle: jlong,
    offset_x: jdouble,
    offset_y: jdouble,
) -> u8 {
    let registry = handles().lock().expect("handle registry lock");
    with_runtime(&registry, handle, "nativeSetContentOffset", |runtime| {
        runtime.set_content_offset(offset_x, offset_y)
    })
    .map(|_| 1)
    .unwrap_or(0)
}

#[no_mangle]
pub extern "system" fn Java_com_luvatrix_app_LuvatrixRuntimeLib_nativeSetAsset(
    mut env: JNIEnv,
    _class: JClass,
    handle: jlong,
    image_id: JString,
    width: jint,
    height: jint,
    rgba: JByteArray,
) -> u8 {
    if width <= 0 || height <= 0 {
        record_message("nativeSetAsset", "asset width and height must be positive");
        return 0;
    }
    let Some(id) = java_to_string(&mut env, &image_id, "nativeSetAsset") else {
        return 0;
    };
    let Some(bytes) = payload_bytes(&mut env, &rgba, "nativeSetAsset") else {
        return 0;
    };
    let expected = width as usize * height as usize * 4;
    if bytes.len() != expected {
        record_message(
            "nativeSetAsset",
            &format!("asset rgba length mismatch: {} != {expected}", bytes.len()),
        );
        return 0;
    }
    let registry = handles().lock().expect("handle registry lock");
    with_runtime(&registry, handle, "nativeSetAsset", |runtime| {
        runtime.insert_asset(&id, width as u32, height as u32, bytes)
    })
    .map(|_| 1)
    .unwrap_or(0)
}

#[no_mangle]
pub extern "system" fn Java_com_luvatrix_app_LuvatrixRuntimeLib_nativeAddFontBytes(
    mut env: JNIEnv,
    _class: JClass,
    handle: jlong,
    name: JString,
    bytes: JByteArray,
) -> u8 {
    let Some(font_name) = java_to_string(&mut env, &name, "nativeAddFontBytes") else {
        return 0;
    };
    let Some(payload) = payload_bytes(&mut env, &bytes, "nativeAddFontBytes") else {
        return 0;
    };
    if font_name.is_empty() {
        record_message("nativeAddFontBytes", "font name must be non-empty");
        return 0;
    }
    let registry = handles().lock().expect("handle registry lock");
    with_runtime(&registry, handle, "nativeAddFontBytes", |runtime| {
        runtime.add_font_bytes(&font_name, payload)
    })
    .map(|_| 1)
    .unwrap_or(0)
}

#[no_mangle]
pub extern "system" fn Java_com_luvatrix_app_LuvatrixRuntimeLib_nativeChecksum(
    _env: JNIEnv,
    _class: JClass,
    handle: jlong,
) -> jlong {
    let registry = handles().lock().expect("handle registry lock");
    with_runtime(&registry, handle, "nativeChecksum", |runtime| {
        runtime.checksum()
    })
    .map(|checksum| checksum as jlong)
    .unwrap_or(-1)
}

#[no_mangle]
pub extern "system" fn Java_com_luvatrix_app_LuvatrixRuntimeLib_nativeFrameRgba(
    env: JNIEnv,
    _class: JClass,
    handle: jlong,
    out: JByteArray,
) -> u8 {
    let length = match env.get_array_length(&out) {
        Ok(length) => length,
        Err(_) => {
            record_message("nativeFrameRgba", "output byte array could not be read");
            return 0;
        }
    };
    if length < 0 {
        record_message("nativeFrameRgba", "output byte array length is negative");
        return 0;
    }
    let mut destination = vec![0u8; length as usize];
    let registry = handles().lock().expect("handle registry lock");
    if with_runtime(&registry, handle, "nativeFrameRgba", |runtime| {
        runtime.frame_rgba_into(&mut destination)
    })
    .is_none()
    {
        return 0;
    }
    // `Vec<u8>` → `&[jbyte]`: same layout, no value conversion needed.
    let raw = unsafe {
        std::slice::from_raw_parts(destination.as_ptr() as *const jbyte, destination.len())
    };
    match env.set_byte_array_region(&out, 0, raw) {
        Ok(()) => 1,
        Err(_) => {
            record_message("nativeFrameRgba", "frame bytes could not be written back");
            0
        }
    }
}

#[no_mangle]
pub extern "system" fn Java_com_luvatrix_app_LuvatrixRuntimeLib_nativeAdapterName(
    mut env: JNIEnv,
    _class: JClass,
    handle: jlong,
) -> jstring {
    let registry = handles().lock().expect("handle registry lock");
    match with_runtime(&registry, handle, "nativeAdapterName", |runtime| {
        Ok::<String, ShellError>(runtime.adapter_name())
    }) {
        Some(name) => java_string(&mut env, &name),
        None => java_string(&mut env, "unavailable"),
    }
}

#[no_mangle]
pub extern "system" fn Java_com_luvatrix_app_LuvatrixRuntimeLib_nativeLastError(
    mut env: JNIEnv,
    _class: JClass,
) -> jstring {
    let message = last_error().lock().expect("last-error lock").clone();
    java_string(&mut env, &message)
}
