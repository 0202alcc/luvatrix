package com.luvatrix.app

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.util.AttributeSet
import android.util.Log
import android.view.Surface
import android.view.SurfaceHolder
import android.view.SurfaceView

/**
 * The Luvatrix Rust-runtime scene view (RUST-11): the Kotlin shell that
 * binds libluvatrix_runtime.so over JNI and renders FULL scene v0
 * documents — the binary encoding v1 payloads the Python scene target
 * routes here instead of the legacy 5-primitive JSON/LVXS packet. Rounded
 * rects, images, and shadows render for the first time on Android, and
 * text shapes through the runtime's cosmic-text pipeline with fonts the
 * app embeds in its own assets (the FFL boundary — never a download, so
 * this view has no network surface at all).
 *
 * The legacy LuvatrixVulkanView (the C++ renderer path) is untouched; it
 * retires in this row's follow-up removal PR, never silently here.
 */
class LuvatrixRuntimeView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null
) : SurfaceView(context, attrs), SurfaceHolder.Callback {
    var framesPresented: Int = 0
        private set
    var lastChecksum: Long = -1L
        private set

    private val renderLock = Any()
    private var runtimeHandle: Long = 0L
    private var runtimeWidth: Int = 0
    private var runtimeHeight: Int = 0
    private var frameBitmap: Bitmap? = null
    private var frameBuffer: ByteArray? = null
    private var pendingFonts: MutableList<Pair<String, ByteArray>> = mutableListOf()
    private val blitPaint = Paint()

    init {
        holder.addCallback(this)
    }

    override fun surfaceCreated(holder: SurfaceHolder) {
        ensureRuntime(holder.surface, holder.surfaceFrame.width(), holder.surfaceFrame.height())
    }

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {
        ensureRuntime(holder.surface, width, height)
    }

    override fun surfaceDestroyed(holder: SurfaceHolder) {
        destroyRuntime()
    }

    /**
     * The presenter contract the Python scene target duck-types on
     * (presentSceneDocument): one full scene v0 document, binary encoding
     * v1. Presenters exposing this API supersede the legacy packet path.
     */
    fun presentSceneDocument(
        payload: ByteArray,
        revision: Int,
        logicalWidth: Int,
        logicalHeight: Int,
        presentationMode: String = ""
    ) {
        synchronized(renderLock) {
            if (runtimeHandle == 0L) {
                Log.w(TAG, "scene document dropped: runtime not ready (revision=$revision)")
                return
            }
            if (!LuvatrixRuntimeLib.nativePresentDocument(runtimeHandle, payload)) {
                Log.w(TAG, "scene document present failed (revision=$revision): ${LuvatrixRuntimeLib.nativeLastError()}")
                return
            }
            lastChecksum = LuvatrixRuntimeLib.nativeChecksum(runtimeHandle)
            framesPresented += 1
            blitFrameLocked()
        }
    }

    /**
     * The retained content-offset revision: transform-only, the runtime
     * re-renders the retained batch without rebuilding geometry.
     */
    fun presentSceneTransform(revision: Int, contentOffsetX: Double, contentOffsetY: Double) {
        synchronized(renderLock) {
            if (runtimeHandle == 0L) return
            if (!LuvatrixRuntimeLib.nativeSetContentOffset(runtimeHandle, contentOffsetX, contentOffsetY)) {
                Log.w(TAG, "scene transform failed (revision=$revision): ${LuvatrixRuntimeLib.nativeLastError()}")
                return
            }
            framesPresented += 1
            blitFrameLocked()
        }
    }

    /** Insert or replace one asset payload (bytes stay in the runtime's table). */
    fun setSceneAsset(imageId: String, width: Int, height: Int, rgba: ByteArray): Boolean {
        synchronized(renderLock) {
            if (runtimeHandle == 0L) return false
            return LuvatrixRuntimeLib.nativeSetAsset(runtimeHandle, imageId, width, height, rgba)
        }
    }

    /** The GPU adapter name (Vulkan on Android), for parity evidence. */
    fun runtimeAdapterName(): String {
        synchronized(renderLock) {
            return if (runtimeHandle == 0L) "unavailable"
            else LuvatrixRuntimeLib.nativeAdapterName(runtimeHandle)
        }
    }

    /** Stop the runtime; presenting again requires a new surface. */
    fun stopRuntime() {
        synchronized(renderLock) {
            destroyRuntimeLocked()
        }
    }

    private fun ensureRuntime(surface: Surface?, width: Int, height: Int) {
        if (width <= 0 || height <= 0 || surface == null || !surface.isValid) return
        synchronized(renderLock) {
            if (runtimeHandle != 0L && runtimeWidth == width && runtimeHeight == height) return
            destroyRuntimeLocked()
            val handle = LuvatrixRuntimeLib.nativeCreate(width, height)
            if (handle == 0L) {
                Log.e(TAG, "runtime create failed (w=$width h=$height): ${LuvatrixRuntimeLib.nativeLastError()}")
                return
            }
            runtimeHandle = handle
            runtimeWidth = width
            runtimeHeight = height
            frameBuffer = ByteArray(width * height * 4)
            frameBitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
            // App-embedded fonts (FFL): register the pending set now that a
            // handle exists, then the app's assets at first use.
            loadFontsFromAssets()
            for ((name, bytes) in pendingFonts) {
                LuvatrixRuntimeLib.nativeAddFontBytes(handle, name, bytes)
            }
            pendingFonts.clear()
            Log.i(TAG, "rust runtime ready on ${LuvatrixRuntimeLib.nativeAdapterName(handle)} (w=$width h=$height)")
        }
    }

    private fun destroyRuntime() {
        synchronized(renderLock) {
            destroyRuntimeLocked()
        }
    }

    private fun destroyRuntimeLocked() {
        if (runtimeHandle != 0L) {
            LuvatrixRuntimeLib.nativeDestroy(runtimeHandle)
            runtimeHandle = 0L
        }
        frameBitmap?.recycle()
        frameBitmap = null
        frameBuffer = null
    }

    /**
     * Register one app-embedded font by bytes. If the runtime is not up
     * yet, the bytes queue and apply on creation (the FFL path is the
     * only font source — never paths, never downloads).
     */
    fun addFontBytes(name: String, bytes: ByteArray) {
        synchronized(renderLock) {
            if (runtimeHandle == 0L) {
                pendingFonts.add(name to bytes)
            } else {
                LuvatrixRuntimeLib.nativeAddFontBytes(runtimeHandle, name, bytes)
            }
        }
    }

    private fun loadFontsFromAssets() {
        val handle = runtimeHandle
        if (handle == 0L) return
        try {
            val entries = context.assets.list("") ?: return
            for (entry in entries) {
                val lower = entry.lowercase()
                if (!lower.endsWith(".ttf") && !lower.endsWith(".otf")) continue
                val bytes = context.assets.open(entry).use { it.readBytes() }
                LuvatrixRuntimeLib.nativeAddFontBytes(handle, entry, bytes)
                Log.i(TAG, "embedded font registered from app assets: $entry")
            }
        } catch (exc: Throwable) {
            Log.w(TAG, "embedded font scan failed: ${exc.message}")
        }
    }

    private fun blitFrameLocked() {
        val surface = holder.surface
        val bitmap = frameBitmap
        val buffer = frameBuffer
        if (surface == null || !surface.isValid || bitmap == null || buffer == null) return
        if (!LuvatrixRuntimeLib.nativeFrameRgba(runtimeHandle, buffer)) {
            Log.w(TAG, "frame readback failed: ${LuvatrixRuntimeLib.nativeLastError()}")
            return
        }
        bitmap.copyPixelsFromBuffer(java.nio.ByteBuffer.wrap(buffer))
        val canvas = holder.lockCanvas() ?: return
        try {
            val scale = minOf(
                canvas.width.toFloat() / bitmap.width,
                canvas.height.toFloat() / bitmap.height,
            )
            val drawWidth = (bitmap.width * scale).toInt().coerceAtLeast(1)
            val drawHeight = (bitmap.height * scale).toInt().coerceAtLeast(1)
            val left = (canvas.width - drawWidth) / 2f
            val top = (canvas.height - drawHeight) / 2f
            canvas.drawColor(Color.BLACK)
            canvas.drawBitmap(
                bitmap,
                null,
                RectF(left, top, left + drawWidth, top + drawHeight),
                blitPaint,
            )
        } finally {
            holder.unlockCanvasAndPost(canvas)
        }
    }

    companion object {
        private const val TAG = "LuvatrixRuntime"
    }
}
