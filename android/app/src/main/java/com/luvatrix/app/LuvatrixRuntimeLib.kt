package com.luvatrix.app

/**
 * The minimal JNI surface of libluvatrix_runtime.so — the Rust runtime the
 * Luvatrix Android shell binds (RUST-11, cargo-ndk aarch64 build).
 *
 * The surface is deliberately minimal and validated (stage F):
 * - create/destroy a runtime handle for a fixed pixel size;
 * - present one binary-encoded scene v0 document (encoding v1, the LVXS
 *   successor) and retained content-offset revisions;
 * - hand the runtime asset bytes and app-embedded font bytes (FFL boundary);
 * - read back the presented frame, its FNV-1a checksum, and the adapter
 *   name (parity evidence), plus the last error for actionable logging.
 *
 * Failures never skip silently: boolean/long results carry the outcome and
 * [nativeLastError] holds the actionable reason.
 */
object LuvatrixRuntimeLib {
    init {
        System.loadLibrary("luvatrix_runtime")
    }

    /** Create a runtime for the given pixel size; 0 on failure. */
    external fun nativeCreate(width: Int, height: Int): Long

    /** Destroy a runtime handle (idempotent; safe on stale handles). */
    external fun nativeDestroy(handle: Long)

    /** Present a binary scene encoding v1 document payload. */
    external fun nativePresentDocument(handle: Long, payload: ByteArray): Boolean

    /** Transform-only revision: retained content offset, no rebuild. */
    external fun nativeSetContentOffset(handle: Long, x: Double, y: Double): Boolean

    /** Insert or replace one asset payload under an opaque image id. */
    external fun nativeSetAsset(handle: Long, imageId: String, width: Int, height: Int, rgba: ByteArray): Boolean

    /** Register one app-embedded font by bytes (never a filesystem path). */
    external fun nativeAddFontBytes(handle: Long, name: String, bytes: ByteArray): Boolean

    /** FNV-1a 64 checksum of the presented frame; -1 on failure. */
    external fun nativeChecksum(handle: Long): Long

    /** Read the presented frame into `out` (exactly width*height*4 bytes). */
    external fun nativeFrameRgba(handle: Long, out: ByteArray): Boolean

    /** The GPU adapter name (Vulkan on Android), for gate evidence. */
    external fun nativeAdapterName(handle: Long): String

    /** The last failure's actionable message, for logging. */
    external fun nativeLastError(): String
}
