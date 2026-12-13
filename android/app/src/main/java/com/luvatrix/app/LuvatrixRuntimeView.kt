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
 * Presentation state is durable across runtime recreation: a surface-size
 * change (rotation, split-screen, multi-window) destroys and rebuilds the
 * runtime handle, and every source — the latest scene document, its
 * retained content-offset revision, registered assets, and the font
 * queue — re-applies to the fresh handle, so a lifecycle change never
 * blanks the view or wedges asset-bearing documents.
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

    // Durable presentation state — the replay contract (survives runtime
    // recreation; applied to every fresh handle):
    // - the latest scene document (queued while no runtime is ready,
    //   replayed after every recreation);
    // - the retained content-offset revision that followed it;
    // - registered asset payloads (the runtime fails closed on missing
    //   assets, so these must outlive the handle);
    // - the font queue (the durable source of truth — never cleared).
    private var lastDocument: ByteArray? = null
    private var lastTransform: Triple<Int, Double, Double>? = null
    private val registeredAssets = LinkedHashMap<String, AssetPayload>()
    private val fontQueue = mutableListOf<Pair<String, ByteArray>>()
    private var assetFontsLoaded: Boolean = false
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
     * The document is durable: queued while no runtime is ready (never
     * dropped), and replayed whenever the runtime is recreated.
     */
    fun presentSceneDocument(
        payload: ByteArray,
        revision: Int,
        logicalWidth: Int,
        logicalHeight: Int,
        presentationMode: String = ""
    ) {
        synchronized(renderLock) {
            lastDocument = payload
            if (runtimeHandle == 0L) {
                Log.i(TAG, "scene document queued; runtime not ready yet (revision=$revision)")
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
     * re-renders the retained batch without rebuilding geometry. The
     * revision is durable and re-applies after runtime recreation, and the
     * parity-evidence checksum refreshes so it always describes the
     * presented frame.
     */
    fun presentSceneTransform(revision: Int, contentOffsetX: Double, contentOffsetY: Double) {
        synchronized(renderLock) {
            if (runtimeHandle == 0L) return
            if (!LuvatrixRuntimeLib.nativeSetContentOffset(runtimeHandle, contentOffsetX, contentOffsetY)) {
                Log.w(TAG, "scene transform failed (revision=$revision): ${LuvatrixRuntimeLib.nativeLastError()}")
                return
            }
            lastTransform = Triple(revision, contentOffsetX, contentOffsetY)
            lastChecksum = LuvatrixRuntimeLib.nativeChecksum(runtimeHandle)
            framesPresented += 1
            blitFrameLocked()
        }
    }

    /**
     * Insert or replace one asset payload (bytes stay in the runtime's
     * table). The registration is durable: it re-applies to every fresh
     * runtime handle, so recreation never wedges image-bearing documents.
     */
    fun setSceneAsset(imageId: String, width: Int, height: Int, rgba: ByteArray): Boolean {
        synchronized(renderLock) {
            registeredAssets[imageId] = AssetPayload(width, height, rgba)
            if (runtimeHandle == 0L) return true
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

    /** Stop the runtime; presenting again requires a new surface. The
     * durable presentation state (document, offset, assets, fonts) stays
     * and re-applies to the next runtime. */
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
            // App-embedded fonts (FFL) enqueue once; the queue is the
            // durable source that re-applies to every handle.
            if (!assetFontsLoaded) {
                loadFontsFromAssets()
                assetFontsLoaded = true
            }
            // Re-apply the durable presentation state to the fresh runtime:
            // fonts, assets, the retained offset revision, and the latest
            // scene document — a surface-size change (rotation,
            // split-screen, multi-window) never blanks the view.
            for ((name, bytes) in fontQueue) {
                LuvatrixRuntimeLib.nativeAddFontBytes(handle, name, bytes)
            }
            for ((imageId, asset) in registeredAssets) {
                LuvatrixRuntimeLib.nativeSetAsset(handle, imageId, asset.width, asset.height, asset.rgba)
            }
            val replay = lastDocument
            if (replay != null) {
                if (LuvatrixRuntimeLib.nativePresentDocument(handle, replay)) {
                    lastTransform?.let { (_, x, y) ->
                        LuvatrixRuntimeLib.nativeSetContentOffset(handle, x, y)
                    }
                    lastChecksum = LuvatrixRuntimeLib.nativeChecksum(handle)
                    blitFrameLocked()
                } else {
                    Log.w(TAG, "scene replay after runtime recreation failed: ${LuvatrixRuntimeLib.nativeLastError()}")
                }
            }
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
     * Register one app-embedded font by bytes (the FFL path — the only
     * font source: never paths, never downloads). The registration joins
     * the durable font queue, so it re-applies to every runtime handle.
     */
    fun addFontBytes(name: String, bytes: ByteArray) {
        synchronized(renderLock) {
            fontQueue.add(name to bytes)
            if (runtimeHandle != 0L) {
                LuvatrixRuntimeLib.nativeAddFontBytes(runtimeHandle, name, bytes)
            }
        }
    }

    private fun loadFontsFromAssets() {
        try {
            val entries = context.assets.list("") ?: return
            for (entry in entries) {
                val lower = entry.lowercase()
                if (!lower.endsWith(".ttf") && !lower.endsWith(".otf")) continue
                val bytes = context.assets.open(entry).use { it.readBytes() }
                addFontBytes(entry, bytes)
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

    private class AssetPayload(val width: Int, val height: Int, val rgba: ByteArray)

    companion object {
        private const val TAG = "LuvatrixRuntime"
    }
}
