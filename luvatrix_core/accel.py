"""
Backend-agnostic array primitives.

Tier 1 — torch:  macOS/Linux/Windows with GPU support (primary).
Tier 2 — numpy:  iOS embedded CPython with numpy wheel installed.
Tier 3 — pure:   iOS fallback when numpy is absent. Backed by bytearray.
                 Supports only the slice/indexing patterns used by luvatrix
                 internals and the hello_world example. matmul/transpose_2d
                 raise NotImplementedError (Multiply write-op is not used
                 on the pure-Python path).

Functions return the same concrete array type they receive. The selected
backend provides defaults such as zeros/from_sequence, while adapters may still
accept another known array type when that type is already available.
"""
from __future__ import annotations

import ctypes as _ctypes
import struct as _struct
import sys as _sys
import traceback as _traceback

try:
    from . import _matrix_rs as _rs_accel
except ImportError:
    _rs_accel = None

try:
    from . import _accel_native as _native_accel
except ImportError:
    _native_accel = None

NATIVE_ACCEL_AVAILABLE = _native_accel is not None or _rs_accel is not None


def _active_native_accel():
    """Fastest available native blit extension (Rust preferred, Cython fallback)."""
    return _rs_accel if _rs_accel is not None else _native_accel

# ── probe for available backends (torch stays lazy until actually loaded) ─────
_np = None
BACKEND_IMPORT_ERROR: str | None = None


def _compact_import_error_part(value: str) -> str:
    value = " ".join(str(value).split())
    marker = "Original error was:"
    if marker in value:
        value = value.split(marker, 1)[1].strip()
    noisy = "IMPORTANT: PLEASE READ THIS FOR ADVICE ON HOW TO SOLVE THIS ISSUE!"
    if noisy in value:
        value = value.split(noisy, 1)[0].strip()
    source_tree = "you should not try to import numpy from its source directory"
    if source_tree in value:
        return value
    return value[:700]


def _loaded_torch():
    """Return torch if already imported in sys.modules without importing it."""
    return _sys.modules.get("torch")


def _is_torch_tensor(value: object) -> bool:
    torch_mod = _loaded_torch()
    if torch_mod is None:
        return False
    is_tensor = getattr(torch_mod, "is_tensor", None)
    return bool(callable(is_tensor) and is_tensor(value))


def __getattr__(name: str):
    if name == "_torch":
        return _loaded_torch()
    if name == "BACKEND":
        if _loaded_torch() is not None:
            return "torch"
        if _np is not None:
            return "numpy"
        return "pure"
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


try:
    import numpy as _np
except Exception as exc:
    if _loaded_torch() is None:
        cause = getattr(exc, "__cause__", None) or getattr(exc, "__context__", None)
        parts: list[str] = []
        if cause is not None:
            parts.append(f"cause:{type(cause).__name__}:{cause}")
        parts.append(f"numpy:{type(exc).__name__}:{exc}")
        tb = "".join(_traceback.format_exception_only(type(exc), exc)).strip()
        if tb:
            parts.append(f"exc_only:{tb}")
        BACKEND_IMPORT_ERROR = " ".join(_compact_import_error_part(part) for part in parts)


# ── Tier 3: pure-Python array ─────────────────────────────────────────────────

class _CTypesView:
    """Minimal .ctypes shim so metal_backend can call .ctypes.data_as() uniformly."""

    def __init__(self, data: bytearray) -> None:
        self._data = data

    def data_as(self, typ):
        buf = (_ctypes.c_uint8 * len(self._data)).from_buffer(self._data)
        return _ctypes.cast(buf, typ)


class _PureArray:
    """
    Minimal uint8/float32 3-D array for the pure-Python backend.
    Only the operations actually called by luvatrix internals and hello_world
    are implemented; everything else raises NotImplementedError.
    """
    __slots__ = ("_data", "shape", "ndim", "dtype")

    def __init__(self, data: bytearray, shape: tuple[int, ...], dtype: str = "uint8") -> None:
        self._data = data
        self.shape = shape
        self.ndim = len(shape)
        self.dtype = dtype

    def copy(self) -> "_PureArray":
        return _PureArray(bytearray(self._data), self.shape, self.dtype)

    def reshape(self, shape: tuple[int, ...]) -> "_PureArray":
        return _PureArray(self._data, shape, self.dtype)

    @property
    def ctypes(self) -> _CTypesView:
        return _CTypesView(self._data)

    def astype(self, dtype: str) -> "_PureArray":
        if dtype == self.dtype:
            return self.copy()
        n_in = len(self._data) // (1 if self.dtype == "uint8" else 4)
        out = bytearray(n_in * (4 if dtype == "float32" else 1))
        if dtype == "float32" and self.dtype == "uint8":
            for i in range(n_in):
                _struct.pack_into("f", out, i * 4, float(self._data[i]))
        elif dtype == "uint8" and self.dtype == "float32":
            for i in range(n_in):
                v = _struct.unpack_from("f", self._data, i * 4)[0]
                out[i] = max(0, min(255, int(round(v))))
        return _PureArray(out, self.shape, dtype)

    def _norm(self, key):
        """Resolve a 3-element index tuple into (y0,y1,x0,x1,c_key)."""
        if not isinstance(key, tuple):
            key = (key,)
        if len(key) == 2:
            key = (*key, slice(None))
        H, W, C = self.shape

        def _sl(k, size):
            if isinstance(k, slice):
                s, e, st = k.indices(size)
                assert st == 1
                return s, e
            return int(k), int(k) + 1

        y0, y1 = _sl(key[0], H)
        x0, x1 = _sl(key[1], W)
        return y0, y1, x0, x1, key[2]

    def __getitem__(self, key):
        H, W, C = self.shape
        y0, y1, x0, x1, c_key = self._norm(key)

        # channel fancy index: x[:, :, [2, 1, 0, 3]]
        if isinstance(c_key, list):
            channels = c_key
            oh, ow, oc = y1 - y0, x1 - x0, len(channels)
            out = bytearray(oh * ow * oc)
            for yi in range(oh):
                for xi in range(ow):
                    src = ((y0 + yi) * W + (x0 + xi)) * C
                    dst = (yi * ow + xi) * oc
                    for ci, ch in enumerate(channels):
                        out[dst + ci] = self._data[src + ch]
            return _PureArray(out, (oh, ow, oc), self.dtype)

        # single channel: x[:, :, c]
        if isinstance(c_key, int):
            c = c_key
            oh, ow = y1 - y0, x1 - x0
            out = bytearray(oh * ow)
            for yi in range(oh):
                for xi in range(ow):
                    out[yi * ow + xi] = self._data[((y0 + yi) * W + (x0 + xi)) * C + c]
            return _PureArray(out, (oh, ow), self.dtype)

        # channel slice: x[y0:y1, x0:x1, :]
        if isinstance(c_key, slice):
            c0, c1, _ = c_key.indices(C)
            oc = c1 - c0
            oh, ow = y1 - y0, x1 - x0
            out = bytearray(oh * ow * oc)
            for yi in range(oh):
                for xi in range(ow):
                    src = ((y0 + yi) * W + (x0 + xi)) * C + c0
                    dst = (yi * ow + xi) * oc
                    out[dst:dst + oc] = self._data[src:src + oc]
            return _PureArray(out, (oh, ow, oc), self.dtype)

        raise IndexError(f"unsupported channel index: {c_key!r}")

    def __setitem__(self, key, value):
        H, W, C = self.shape

        # bool mask assignment: x[bool_mask] = array  (MAGENTA fill in sanitize)
        if isinstance(key, _PureArray) and key.dtype == "uint8" and key.ndim == 2:
            mask = key
            if isinstance(value, _PureArray):
                val_bytes = bytes(value._data[:C])
            else:
                val_bytes = bytes(int(v) & 0xFF for v in value)
            for yi in range(H):
                for xi in range(W):
                    if mask._data[yi * W + xi]:
                        base = (yi * W + xi) * C
                        self._data[base:base + C] = val_bytes
            return

        y0, y1, x0, x1, c_key = self._norm(key)

        # single channel scalar: x[:, :, c] = val
        if isinstance(c_key, int):
            c = c_key
            v = int(value) & 0xFF
            for yi in range(y0, y1):
                for xi in range(x0, x1):
                    self._data[((yi * W) + xi) * C + c] = v
            return

        # channel slice
        if isinstance(c_key, slice):
            c0, c1, _ = c_key.indices(C)
            oc = c1 - c0
            if isinstance(value, (tuple, list)):
                vals = bytes(int(v) & 0xFF for v in value)
                for yi in range(y0, y1):
                    for xi in range(x0, x1):
                        base = ((yi * W) + xi) * C + c0
                        self._data[base:base + oc] = vals
            elif isinstance(value, (int, float)):
                v = int(value) & 0xFF
                for yi in range(y0, y1):
                    for xi in range(x0, x1):
                        base = ((yi * W) + xi) * C + c0
                        for ci in range(oc):
                            self._data[base + ci] = v
            elif isinstance(value, _PureArray):
                src_H, src_W, src_C = value.shape
                for yi in range(y1 - y0):
                    for xi in range(x1 - x0):
                        src = (yi * src_W + xi) * src_C
                        dst = ((y0 + yi) * W + (x0 + xi)) * C + c0
                        self._data[dst:dst + oc] = value._data[src:src + min(src_C, oc)]
            else:
                raise TypeError(f"unsupported rhs type: {type(value)!r}")
            return

        raise IndexError(f"unsupported channel key in __setitem__: {c_key!r}")

    def sum(self) -> int:
        if self.dtype == "uint8":
            return sum(self._data)
        n = len(self._data) // 4
        return sum(_struct.unpack_from("f", self._data, i * 4)[0] for i in range(n))


def _shape_numel(shape: tuple[int, ...]) -> int:
    n = 1
    for size in shape:
        n *= int(size)
    return n


def _pure_item_size(x: _PureArray) -> int:
    if x.dtype == "uint8":
        return 1
    if x.dtype == "float32":
        return 4
    raise TypeError(f"unsupported pure array dtype for roll: {x.dtype!r}")


def _single_roll_shift(shifts) -> int:
    if isinstance(shifts, (tuple, list)):
        if len(shifts) != 1:
            raise ValueError("flat roll expects a single shift when dims is None")
        return int(shifts[0])
    return int(shifts)


def filled_rgba(height: int, width: int, rgba: tuple[int, int, int, int]):
    """Allocate isolated uint8 RGBA storage filled with one color."""
    pixel = from_sequence(list(rgba), (1, 1, 4))
    return broadcast_to_clone(pixel, (int(height), int(width), 4))


def _normalize_roll_specs(shifts, dims, ndim: int) -> tuple[tuple[int, int], ...]:
    if isinstance(dims, int):
        axes = (dims,)
    elif isinstance(dims, (tuple, list)):
        axes = tuple(int(axis) for axis in dims)
    else:
        raise TypeError("dims must be an int, a tuple/list of ints, or None")
    if not axes:
        return ()
    if isinstance(shifts, (tuple, list)):
        shift_values = tuple(int(shift) for shift in shifts)
    else:
        shift_values = (int(shifts),) * len(axes)
    if len(shift_values) != len(axes):
        raise ValueError("shifts and dims must have the same length")

    specs: list[tuple[int, int]] = []
    for shift, axis in zip(shift_values, axes):
        if axis < 0:
            axis += ndim
        if axis < 0 or axis >= ndim:
            raise IndexError(f"roll axis {axis} out of range for array with {ndim} dimensions")
        specs.append((shift, axis))
    return tuple(specs)


def _roll_pure_flat(x: _PureArray, shift: int) -> _PureArray:
    total_items = _shape_numel(x.shape)
    if total_items <= 0:
        return x.copy()
    shift %= total_items
    if shift == 0:
        return x.copy()

    item_size = _pure_item_size(x)
    shift_bytes = shift * item_size
    out = x.copy()
    out._data[:shift_bytes] = x._data[-shift_bytes:]
    out._data[shift_bytes:] = x._data[:-shift_bytes]
    return out


def _roll_pure_axis(x: _PureArray, shift: int, axis: int) -> _PureArray:
    axis_size = int(x.shape[axis])
    if axis_size <= 0:
        return x.copy()
    shift %= axis_size
    if shift == 0:
        return x.copy()

    item_size = _pure_item_size(x)
    before = _shape_numel(x.shape[:axis])
    after = _shape_numel(x.shape[axis + 1 :])
    element_block_bytes = after * item_size
    axis_block_bytes = axis_size * element_block_bytes
    head_bytes = shift * element_block_bytes
    split = (axis_size - shift) * element_block_bytes
    out = x.copy()
    for prefix in range(before):
        base = prefix * axis_block_bytes
        end = base + axis_block_bytes
        out._data[base : base + head_bytes] = x._data[base + split : end]
        out._data[base + head_bytes : end] = x._data[base : base + split]
    return out


def blit(destination, source, *, x: int, y: int):
    """Copy a 3-D tile into a matrix in place, clipping at its boundaries."""
    if getattr(destination, "ndim", None) != 3 or getattr(source, "ndim", None) != 3:
        raise ValueError("blit expects 3-D destination and source arrays")

    destination_height, destination_width, destination_channels = (
        int(value) for value in destination.shape
    )
    source_height, source_width, source_channels = (int(value) for value in source.shape)
    if destination_channels != source_channels:
        raise ValueError(
            "blit source and destination must have the same channel count: "
            f"{source_channels} != {destination_channels}"
        )
    if getattr(destination, "dtype", None) != getattr(source, "dtype", None):
        raise ValueError("blit source and destination must have the same dtype")
    if source is destination:
        source = clone(source)

    x = int(x)
    y = int(y)
    destination_x0 = max(0, x)
    destination_y0 = max(0, y)
    destination_x1 = min(destination_width, x + source_width)
    destination_y1 = min(destination_height, y + source_height)
    if destination_x0 >= destination_x1 or destination_y0 >= destination_y1:
        return destination

    source_x0 = destination_x0 - x
    source_y0 = destination_y0 - y
    copy_width = destination_x1 - destination_x0
    copy_height = destination_y1 - destination_y0

    if isinstance(destination, _PureArray) and isinstance(source, _PureArray):
        item_size = _pure_item_size(destination)
        row_bytes = copy_width * destination_channels * item_size
        for row in range(copy_height):
            source_start = (
                ((source_y0 + row) * source_width + source_x0)
                * source_channels
                * item_size
            )
            destination_start = (
                ((destination_y0 + row) * destination_width + destination_x0)
                * destination_channels
                * item_size
            )
            destination._data[destination_start : destination_start + row_bytes] = source._data[
                source_start : source_start + row_bytes
            ]
        return destination

    destination[
        destination_y0:destination_y1,
        destination_x0:destination_x1,
        :,
    ] = source[
        source_y0 : source_y0 + copy_height,
        source_x0 : source_x0 + copy_width,
        :,
    ]
    return destination


def alpha_blit(destination, source, *, x: int, y: int, mask=None):
    """Source-over composite an RGBA tile into a matrix with clipping.

    ``mask`` may be a uint8 ``(height, width)`` or ``(height, width, 1)``
    coverage array. A value of 0 preserves the destination and 255 applies the
    source alpha unchanged.
    """
    if getattr(destination, "ndim", None) != 3 or getattr(source, "ndim", None) != 3:
        raise ValueError("alpha_blit expects 3-D destination and source arrays")
    destination_height, destination_width, destination_channels = (
        int(value) for value in destination.shape
    )
    source_height, source_width, source_channels = (int(value) for value in source.shape)
    if destination_channels != 4 or source_channels != 4:
        raise ValueError("alpha_blit expects RGBA arrays with four channels")
    if getattr(destination, "dtype", None) != getattr(source, "dtype", None):
        raise ValueError("alpha_blit source and destination must have the same dtype")
    destination_backend = _array_backend_name(destination)
    if destination_backend is None or _array_backend_name(source) != destination_backend:
        raise TypeError("alpha_blit source and destination must use the same supported array backend")
    if not _is_uint8_array(destination) or not _is_uint8_array(source):
        raise ValueError("alpha_blit expects uint8 source and destination arrays")
    if mask is not None:
        mask_shape = tuple(int(value) for value in getattr(mask, "shape", ()))
        if mask_shape not in ((source_height, source_width), (source_height, source_width, 1)):
            raise ValueError(
                "alpha_blit mask must match the source height and width with one coverage channel"
            )
        if _array_backend_name(mask) != destination_backend:
            raise TypeError("alpha_blit mask must use the same array backend as the destination")
        if not _is_uint8_array(mask):
            raise ValueError("alpha_blit mask must use uint8 coverage values")
    if source is destination:
        source = clone(source)

    x = int(x)
    y = int(y)
    destination_x0 = max(0, x)
    destination_y0 = max(0, y)
    destination_x1 = min(destination_width, x + source_width)
    destination_y1 = min(destination_height, y + source_height)
    if destination_x0 >= destination_x1 or destination_y0 >= destination_y1:
        return destination

    source_x0 = destination_x0 - x
    source_y0 = destination_y0 - y
    copy_width = destination_x1 - destination_x0
    copy_height = destination_y1 - destination_y0

    if isinstance(destination, _PureArray) and isinstance(source, _PureArray):
        _alpha_blit_pure(
            destination,
            source,
            mask,
            destination_x0=destination_x0,
            destination_y0=destination_y0,
            source_x0=source_x0,
            source_y0=source_y0,
            copy_width=copy_width,
            copy_height=copy_height,
        )
        return destination

    destination_view = destination[
        destination_y0:destination_y1,
        destination_x0:destination_x1,
        :,
    ]
    source_view = source[
        source_y0 : source_y0 + copy_height,
        source_x0 : source_x0 + copy_width,
        :,
    ]
    mask_view = None
    if mask is not None:
        if len(mask.shape) == 2:
            mask_view = mask[
                source_y0 : source_y0 + copy_height,
                source_x0 : source_x0 + copy_width,
            ]
        else:
            mask_view = mask[
                source_y0 : source_y0 + copy_height,
                source_x0 : source_x0 + copy_width,
                0,
            ]

    if _is_torch_tensor(destination_view):
        destination[destination_y0:destination_y1, destination_x0:destination_x1, :] = (
            _alpha_composite_torch(destination_view, source_view, mask_view)
        )
        return destination
    if _np is not None and isinstance(destination_view, _np.ndarray):
        destination[destination_y0:destination_y1, destination_x0:destination_x1, :] = (
            _alpha_composite_numpy(destination_view, source_view, mask_view)
        )
        return destination
    raise TypeError("alpha_blit source and destination must use the same supported array backend")


def _array_backend_name(value):
    if isinstance(value, _PureArray):
        return "pure"
    if _is_torch_tensor(value):
        return "torch"
    if _np is not None and isinstance(value, _np.ndarray):
        return "numpy"
    return None


def _is_uint8_array(value):
    if isinstance(value, _PureArray):
        return value.dtype == "uint8"
    return is_uint8(value)


def _alpha_blit_pure(
    destination,
    source,
    mask,
    *,
    destination_x0,
    destination_y0,
    source_x0,
    source_y0,
    copy_width,
    copy_height,
):
    destination_width = int(destination.shape[1])
    source_width = int(source.shape[1])
    mask_width = int(mask.shape[1]) if mask is not None else 0
    mask_channels = int(mask.shape[2]) if mask is not None and mask.ndim == 3 else 1
    native_accel = _active_native_accel()
    if native_accel is not None:
        native_accel.alpha_blit_rgba_u8(
            destination._data,
            destination_width,
            source._data,
            source_width,
            mask._data if mask is not None else None,
            mask_width,
            mask_channels,
            int(destination_x0),
            int(destination_y0),
            int(source_x0),
            int(source_y0),
            int(copy_width),
            int(copy_height),
        )
        return
    for row in range(copy_height):
        for column in range(copy_width):
            source_pixel = ((source_y0 + row) * source_width + source_x0 + column) * 4
            destination_pixel = (
                (destination_y0 + row) * destination_width + destination_x0 + column
            ) * 4
            coverage = 255
            if mask is not None:
                mask_pixel = (
                    (source_y0 + row) * mask_width + source_x0 + column
                ) * mask_channels
                coverage = int(mask._data[mask_pixel])
            source_alpha = (int(source._data[source_pixel + 3]) * coverage + 127) // 255
            if source_alpha <= 0:
                continue
            destination_alpha = int(destination._data[destination_pixel + 3])
            output_alpha = source_alpha + (
                destination_alpha * (255 - source_alpha) + 127
            ) // 255
            for channel in range(3):
                numerator = (
                    int(source._data[source_pixel + channel]) * source_alpha * 255
                    + int(destination._data[destination_pixel + channel])
                    * destination_alpha
                    * (255 - source_alpha)
                )
                denominator = output_alpha * 255
                output_channel = (
                    0 if denominator <= 0 else (numerator + denominator // 2) // denominator
                )
                destination._data[destination_pixel + channel] = max(0, min(255, output_channel))
            destination._data[destination_pixel + 3] = output_alpha


def blend_solid_mask_rgba_pure(destination, mask, *, x: int, y: int, color) -> None:
    """Blend one solid RGBA color through a pure-backend coverage mask."""
    if not isinstance(destination, _PureArray) or not isinstance(mask, _PureArray):
        raise TypeError("blend_solid_mask_rgba_pure expects pure-backend arrays")
    if destination.ndim != 3 or destination.shape[2] != 4 or mask.ndim != 2:
        raise ValueError("blend_solid_mask_rgba_pure expects RGBA destination and 2-D mask")
    frame_height, frame_width, _ = destination.shape
    mask_height, mask_width = mask.shape
    rgba = tuple(int(value) for value in color)
    if len(rgba) != 4 or any(value < 0 or value > 255 for value in rgba):
        raise ValueError("color must contain four uint8 channel values")
    native_accel = _active_native_accel()
    if native_accel is not None:
        native_accel.blend_solid_mask_rgba_u8(
            destination._data,
            int(frame_width),
            int(frame_height),
            mask._data,
            int(mask_width),
            int(mask_height),
            int(x),
            int(y),
            *rgba,
        )
        return
    _blend_solid_mask_rgba_python(
        destination._data,
        frame_width=frame_width,
        frame_height=frame_height,
        mask_data=mask._data,
        mask_width=mask_width,
        mask_height=mask_height,
        x=int(x),
        y=int(y),
        color=rgba,
    )


def _blend_solid_mask_rgba_python(
    destination_data,
    *,
    frame_width,
    frame_height,
    mask_data,
    mask_width,
    mask_height,
    x,
    y,
    color,
):
    for mask_y in range(mask_height):
        frame_y = y + mask_y
        if frame_y < 0 or frame_y >= frame_height:
            continue
        for mask_x in range(mask_width):
            frame_x = x + mask_x
            if frame_x < 0 or frame_x >= frame_width:
                continue
            coverage = int(mask_data[mask_y * mask_width + mask_x])
            if coverage <= 0:
                continue
            source_alpha = (coverage / 255.0) * (float(color[3]) / 255.0)
            pixel = (frame_y * frame_width + frame_x) * 4
            destination_alpha = destination_data[pixel + 3] / 255.0
            output_alpha = source_alpha + destination_alpha * (1.0 - source_alpha)
            safe_alpha = output_alpha if output_alpha > 1e-6 else 1.0
            for channel in range(3):
                destination = float(destination_data[pixel + channel])
                source = float(color[channel])
                output = (
                    source * source_alpha
                    + destination * destination_alpha * (1.0 - source_alpha)
                ) / safe_alpha
                destination_data[pixel + channel] = max(0, min(255, int(round(output))))
            destination_data[pixel + 3] = max(
                0,
                min(255, int(round(output_alpha * 255.0))),
            )


def _alpha_composite_torch(destination, source, mask):
    torch_mod = _loaded_torch()
    if torch_mod is None:
        raise RuntimeError("torch is not loaded")
    destination = destination.to(torch_mod.int32)
    source = source.to(torch_mod.int32)
    source_alpha = source[..., 3]
    if mask is not None:
        source_alpha = (source_alpha * mask.to(torch_mod.int32) + 127) // 255
    destination_alpha = destination[..., 3]
    output_alpha = source_alpha + (destination_alpha * (255 - source_alpha) + 127) // 255
    numerator = (
        source[..., :3] * source_alpha[..., None] * 255
        + destination[..., :3]
        * destination_alpha[..., None]
        * (255 - source_alpha[..., None])
    )
    denominator = output_alpha[..., None] * 255
    output_rgb = torch_mod.where(
        denominator > 0,
        (numerator + denominator // 2) // torch_mod.clamp(denominator, min=1),
        0,
    )
    return torch_mod.cat((output_rgb, output_alpha[..., None]), dim=-1).to(torch_mod.uint8)


def _alpha_composite_numpy(destination, source, mask):
    destination = destination.astype(_np.int64)
    source = source.astype(_np.int64)
    source_alpha = source[..., 3]
    if mask is not None:
        source_alpha = (source_alpha * mask.astype(_np.int64) + 127) // 255
    destination_alpha = destination[..., 3]
    output_alpha = source_alpha + (destination_alpha * (255 - source_alpha) + 127) // 255
    numerator = (
        source[..., :3] * source_alpha[..., None] * 255
        + destination[..., :3]
        * destination_alpha[..., None]
        * (255 - source_alpha[..., None])
    )
    denominator = output_alpha[..., None] * 255
    output_rgb = _np.zeros_like(numerator)
    _np.floor_divide(
        numerator + denominator // 2,
        _np.maximum(denominator, 1),
        out=output_rgb,
        where=denominator > 0,
    )
    return _np.concatenate((output_rgb, output_alpha[..., None]), axis=-1).astype(_np.uint8)


# ── Runtime-dispatched array primitives (torch -> numpy -> pure) ──────────────


def zeros(shape: tuple[int, ...]):
    torch_mod = _loaded_torch()
    if torch_mod is not None:
        return torch_mod.zeros(shape, dtype=torch_mod.uint8)
    if _np is not None:
        return _np.zeros(shape, dtype=_np.uint8)
    n = _shape_numel(shape)
    return _PureArray(bytearray(n), shape, "uint8")


def from_sequence(values: list[int], shape: tuple[int, ...]):
    torch_mod = _loaded_torch()
    if torch_mod is not None:
        return torch_mod.tensor(values, dtype=torch_mod.uint8).reshape(shape)
    if _np is not None:
        return _np.array(values, dtype=_np.uint8).reshape(shape)
    n = _shape_numel(shape)
    data = bytearray(n)
    flat = [int(v) & 0xFF for v in values]
    for i in range(n):
        data[i] = flat[i % len(flat)]
    return _PureArray(data, shape, "uint8")


def clone(x):
    if _is_torch_tensor(x):
        return x.clone()
    if _np is not None and isinstance(x, _np.ndarray):
        return x.copy()
    if isinstance(x, _PureArray):
        return x.copy()
    return x


def numel(x) -> int:
    if _is_torch_tensor(x):
        return int(x.numel())
    if _np is not None and isinstance(x, _np.ndarray):
        return int(x.size)
    if isinstance(x, _PureArray):
        return _shape_numel(x.shape)
    return int(x.size) if hasattr(x, "size") else _shape_numel(x.shape)


def reshape(x, shape: tuple[int, ...]):
    return x.reshape(shape)


def broadcast_to_clone(x, shape: tuple[int, ...]):
    if _is_torch_tensor(x):
        return x.expand(shape).clone()
    if _np is not None and isinstance(x, _np.ndarray):
        return _np.broadcast_to(x, shape).copy()
    if isinstance(x, _PureArray):
        H, W, C = shape
        pixel_bytes = C * _pure_item_size(x)
        data = x._data[:pixel_bytes] * (H * W)
        return _PureArray(data, shape, x.dtype)
    raise TypeError(f"broadcast_to_clone expects a tensor, numpy array, or _PureArray, got {type(x)!r}")


def roll(x, shifts, dims=None):
    if _is_torch_tensor(x):
        return _loaded_torch().roll(x, shifts=shifts, dims=dims)
    if _np is not None and isinstance(x, _np.ndarray):
        return _np.roll(x, shift=shifts, axis=dims)
    if isinstance(x, _PureArray):
        if dims is None:
            return _roll_pure_flat(x, _single_roll_shift(shifts))
        out = x
        specs = _normalize_roll_specs(shifts, dims, x.ndim)
        if not specs:
            return x.copy()
        for shift, axis in specs:
            out = _roll_pure_axis(out, shift, axis)
        return out
    raise TypeError(f"roll expects a tensor, numpy array, or _PureArray, got {type(x)!r}")


def isfinite(x):
    if _is_torch_tensor(x):
        return _loaded_torch().isfinite(x)
    if _np is not None and isinstance(x, _np.ndarray):
        return _np.isfinite(x)
    if isinstance(x, _PureArray):
        data = bytearray(len(x._data))
        for i in range(len(data)):
            data[i] = 1
        return _PureArray(data, x.shape, "uint8")
    raise TypeError(f"isfinite expects a tensor, numpy array, or _PureArray, got {type(x)!r}")


def all_finite(x) -> bool:
    if _is_torch_tensor(x):
        return bool(_loaded_torch().isfinite(x).all())
    if _np is not None and isinstance(x, _np.ndarray):
        return bool(_np.all(_np.isfinite(x)))
    if isinstance(x, _PureArray):
        return True
    raise TypeError(f"all_finite expects a tensor, numpy array, or _PureArray, got {type(x)!r}")


def any_over_last_dim(x):
    if _is_torch_tensor(x):
        return _loaded_torch().any(x, dim=-1)
    if _np is not None and isinstance(x, _np.ndarray):
        return _np.any(x, axis=-1)
    if isinstance(x, _PureArray):
        H, W, C = x.shape
        out = bytearray(H * W)
        for i in range(H * W):
            base = i * C
            out[i] = 1 if any(x._data[base + c] for c in range(C)) else 0
        return _PureArray(out, (H, W), "uint8")
    raise TypeError(f"any_over_last_dim expects a tensor, numpy array, or _PureArray, got {type(x)!r}")


def clamp(x, lo: float, hi: float):
    if _is_torch_tensor(x):
        return _loaded_torch().clamp(x, lo, hi)
    if _np is not None and isinstance(x, _np.ndarray):
        return _np.clip(x, lo, hi)
    if isinstance(x, _PureArray):
        if x.dtype != "float32":
            raise TypeError(f"clamp expects float32 _PureArray, got {x.dtype!r}")
        data = bytearray(len(x._data))
        n = len(x._data) // 4
        for i in range(n):
            v = _struct.unpack_from("f", x._data, i * 4)[0]
            _struct.pack_into("f", data, i * 4, max(lo, min(hi, v)))
        return _PureArray(data, x.shape, "float32")
    raise TypeError(f"clamp expects a tensor, numpy array, or _PureArray, got {type(x)!r}")


def round_arr(x):
    if _is_torch_tensor(x):
        return _loaded_torch().round(x)
    if _np is not None and isinstance(x, _np.ndarray):
        return _np.round(x)
    if isinstance(x, _PureArray):
        if x.dtype != "float32":
            raise TypeError(f"round_arr expects float32 _PureArray, got {x.dtype!r}")
        data = bytearray(len(x._data))
        n = len(x._data) // 4
        for i in range(n):
            v = _struct.unpack_from("f", x._data, i * 4)[0]
            _struct.pack_into("f", data, i * 4, float(round(v)))
        return _PureArray(data, x.shape, "float32")
    raise TypeError(f"round_arr expects a tensor, numpy array, or _PureArray, got {type(x)!r}")


def matmul(a, b):
    a_torch = _is_torch_tensor(a)
    b_torch = _is_torch_tensor(b)
    if a_torch or b_torch:
        torch_mod = _loaded_torch()
        if not a_torch and _np is not None and isinstance(a, _np.ndarray):
            a = torch_mod.from_numpy(a)
        if not b_torch and _np is not None and isinstance(b, _np.ndarray):
            b = torch_mod.from_numpy(b)
        return torch_mod.matmul(a, b)
    if _np is not None and (isinstance(a, _np.ndarray) or isinstance(b, _np.ndarray)):
        return _np.matmul(a, b)
    raise NotImplementedError("matmul not implemented in pure-Python backend (Multiply write-op is unsupported)")


def transpose_2d(x):
    if _is_torch_tensor(x):
        return x.transpose(0, 1)
    if _np is not None and isinstance(x, _np.ndarray):
        return x.T
    raise NotImplementedError("transpose_2d not implemented in pure-Python backend")


def to_float32(x):
    if _is_torch_tensor(x):
        return x.to(_loaded_torch().float32)
    if _np is not None and isinstance(x, _np.ndarray):
        return x.astype(_np.float32)
    if isinstance(x, _PureArray):
        return x.astype("float32")
    raise TypeError(f"to_float32 expects a tensor, numpy array, or _PureArray, got {type(x)!r}")


def to_uint8(x):
    if _is_torch_tensor(x):
        return x.to(_loaded_torch().uint8)
    if _np is not None and isinstance(x, _np.ndarray):
        return x.astype(_np.uint8)
    if isinstance(x, _PureArray):
        return x.astype("uint8")
    raise TypeError(f"to_uint8 expects a tensor, numpy array, or _PureArray, got {type(x)!r}")


def is_array(x: object) -> bool:
    if _is_torch_tensor(x):
        return True
    if _np is not None and isinstance(x, _np.ndarray):
        return True
    if _np is None and _loaded_torch() is None:
        return isinstance(x, _PureArray)
    return False


def is_uint8(x: object) -> bool:
    torch_mod = _loaded_torch()
    if torch_mod is not None and _is_torch_tensor(x):
        return x.dtype == torch_mod.uint8
    if _np is not None and isinstance(x, _np.ndarray):
        return x.dtype == _np.uint8
    if isinstance(x, _PureArray):
        return x.dtype == "uint8"
    return False


def to_contiguous_numpy(x):
    if _is_torch_tensor(x):
        return x.contiguous().numpy()
    if isinstance(x, _PureArray):
        return x
    if _np is not None:
        return _np.ascontiguousarray(x)
    return clone(x)


def coerce_float32(value, expected_shape: tuple[int, ...], label: str):
    torch_mod = _loaded_torch()
    if _np is not None and isinstance(value, _np.ndarray):
        if tuple(value.shape) != expected_shape:
            raise ValueError(f"{label} has invalid shape: {tuple(value.shape)} expected {expected_shape}")
        if torch_mod is not None:
            return torch_mod.from_numpy(value.astype(_np.float32))
        return value.astype(_np.float32)
    if torch_mod is not None and _is_torch_tensor(value):
        if tuple(value.shape) != expected_shape:
            raise ValueError(f"{label} has invalid shape: {tuple(value.shape)} expected {expected_shape}")
        if value.dtype == torch_mod.bool:
            return value.to(torch_mod.float32)
        if value.is_floating_point() or value.dtype in (
            torch_mod.int8,
            torch_mod.int16,
            torch_mod.int32,
            torch_mod.int64,
            torch_mod.uint8,
        ):
            return value.to(torch_mod.float32)
        raise ValueError(f"{label} must be a numeric tensor, got {value.dtype}")
    if isinstance(value, _PureArray):
        if tuple(value.shape) != expected_shape:
            raise ValueError(f"{label} has invalid shape: {tuple(value.shape)} expected {expected_shape}")
        return value.astype("float32")
    if torch_mod is not None:
        raise ValueError(f"{label} must be a torch.Tensor or numpy array, got {type(value)!r}")
    if _np is not None:
        raise ValueError(f"{label} must be a numpy array, got {type(value)!r}")
    raise ValueError(f"{label} must be a _PureArray in pure-Python backend, got {type(value)!r}")
