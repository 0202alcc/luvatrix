/// FNV-1a 64-bit checksum over a byte slice — the golden gate for headless
/// frame output. Chosen for zero dependencies and stable output across
/// platforms; the goldens are captured per lane (lavapipe in CI).
pub fn fnv1a64(bytes: &[u8]) -> u64 {
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    for byte in bytes {
        hash ^= u64::from(*byte);
        hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
    }
    hash
}
