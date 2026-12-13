"""Generated binding seam (compiler output — regenerate, do not edit).

Repeat-region metadata for the #409 binding conventions: hand code
pairs each region with runtime records in the documented shape —
a record is `{"properties": {...}, "data": {...}}` (or a flat
text mapping); `properties` selects the row variant by subset match
and `data` binds TEXT nodes by node name (see the `fields` tuple).
The compiled rows paint the frozen dump state; rebinding rows with
live records is the hand-written seam (NATIVE-05 wires the demo data).
"""

REPEAT_REGIONS = {
    '6492:42159': {
        'component_set_id': '6492:6001',
        'fields': ('title', 'meta'),
        'pitch': 64.0,
        'row_height': 56.0,
        'row_width': 366.0,
        'template_instance_id': '6492:42160',
    },
}
