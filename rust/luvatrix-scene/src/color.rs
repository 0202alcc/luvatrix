use serde::de::{Error as DeError, SeqAccess, Visitor};
use serde::ser::SerializeSeq;
use serde::{Deserialize, Deserializer, Serialize, Serializer};
use std::fmt;

/// An RGBA color. Channels are normalized to 0-255 exactly like the Python
/// `_rgba` helper: out-of-range integers clamp, and a channel count other
/// than 4 is rejected.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Rgba(pub u8, pub u8, pub u8, pub u8);

impl Rgba {
    pub const BLACK: Rgba = Rgba(0, 0, 0, 255);
    pub const WHITE: Rgba = Rgba(255, 255, 255, 255);
    pub const TRANSPARENT: Rgba = Rgba(0, 0, 0, 0);

    /// Mirror of the Python `_rgba` clamp: each channel to 0-255.
    pub fn from_channels(channels: [i64; 4]) -> Rgba {
        Rgba(
            channels[0].clamp(0, 255) as u8,
            channels[1].clamp(0, 255) as u8,
            channels[2].clamp(0, 255) as u8,
            channels[3].clamp(0, 255) as u8,
        )
    }
}

impl Serialize for Rgba {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: Serializer,
    {
        let mut seq = serializer.serialize_seq(Some(4))?;
        seq.serialize_element(&self.0)?;
        seq.serialize_element(&self.1)?;
        seq.serialize_element(&self.2)?;
        seq.serialize_element(&self.3)?;
        seq.end()
    }
}

impl<'de> Deserialize<'de> for Rgba {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: Deserializer<'de>,
    {
        struct RgbaVisitor;

        impl<'de> Visitor<'de> for RgbaVisitor {
            type Value = Rgba;

            fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                formatter.write_str("an RGBA color: an array of exactly 4 integer channels")
            }

            fn visit_seq<A>(self, mut seq: A) -> Result<Self::Value, A::Error>
            where
                A: SeqAccess<'de>,
            {
                let mut channels = [0i64; 4];
                for slot in channels.iter_mut() {
                    match seq.next_element::<i64>()? {
                        Some(value) => *slot = value,
                        None => {
                            return Err(DeError::custom("RGBA color must have exactly 4 channels"))
                        }
                    }
                }
                if seq.next_element::<i64>()?.is_some() {
                    return Err(DeError::custom("RGBA color must have exactly 4 channels"));
                }
                Ok(Rgba::from_channels(channels))
            }
        }

        deserializer.deserialize_seq(RgbaVisitor)
    }
}
