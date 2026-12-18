//! Reuse one encoded frame when WGC has supplied no new pixels. Lookups
//! happen only after the live capture and window ownership checks.

use std::rc::{Rc, Weak};

use freefall_client_core::backend::Frame;
use freefall_client_core::privacy::TargetBinding;

use crate::frame::{self, Bgra, Layer};

pub(super) struct Source {
    pub image: Rc<Bgra>,
    pub origin: [f64; 2],
    pub keep: [f64; 4],
}

struct Stamp {
    // A stream installs a fresh Rc for each readback. A Weak preserves
    // allocation identity without extending the life of the raw pixels.
    image: Weak<Bgra>,
    origin: [f64; 2],
    keep: [f64; 4],
}

pub(super) struct CachedFrame {
    region: [f64; 4],
    sources: Vec<Stamp>,
    frame: Frame,
}

impl CachedFrame {
    fn matches(&self, region: [f64; 4], owner: Option<TargetBinding>, sources: &[Source]) -> bool {
        self.frame.owner == owner
            && self.region == region
            && self.sources.len() == sources.len()
            && self.sources.iter().zip(sources).all(|(old, new)| {
                old.image.ptr_eq(&Rc::downgrade(&new.image)) && old.origin == new.origin && old.keep == new.keep
            })
    }

    pub(super) fn encode(
        cache: &mut Option<Self>,
        region: [f64; 4],
        owner: Option<TargetBinding>,
        sources: &[Source],
        jpeg: impl FnOnce(&Bgra) -> Result<Vec<u8>, String>,
    ) -> Result<Frame, String> {
        if let Some(hit) = cache.as_ref().filter(|c| c.matches(region, owner, sources)) {
            return Ok(hit.frame.clone());
        }
        *cache = None;
        let first = sources.first().ok_or("capture: no source")?;
        let image = if owner.is_some() {
            let layers: Vec<_> = sources
                .iter()
                .map(|s| Layer {
                    image: &s.image,
                    origin: s.origin,
                    keep: s.keep,
                })
                .collect();
            frame::composite(region, &layers)
        } else {
            frame::crop(&first.image, first.origin, region)?
        };
        let image = frame::downscale(image, frame::MAX_WIDTH);
        let frame = Frame {
            jpeg: jpeg(&image)?,
            width: image.width,
            height: image.height,
            owner,
        };
        *cache = Some(Self {
            region,
            sources: sources
                .iter()
                .map(|s| Stamp {
                    image: Rc::downgrade(&s.image),
                    origin: s.origin,
                    keep: s.keep,
                })
                .collect(),
            frame: frame.clone(),
        });
        Ok(frame)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const REGION: [f64; 4] = [0., 0., 3., 2.];
    const OWNER: TargetBinding = TargetBinding { pid: 7, start_time: 1 };

    fn source() -> Source {
        let mut image = Bgra::black(3, 2);
        image.data[0] = 65;
        Source {
            image: Rc::new(image),
            origin: [0., 0.],
            keep: REGION,
        }
    }

    fn pixels(image: &Bgra) -> Result<Vec<u8>, String> {
        Ok(image.data.clone())
    }

    #[test]
    fn unchanged_frame_reuses_bytes_without_retaining_raw_images() {
        let mut cache = None;
        let sources = [source()];
        let weak = Rc::downgrade(&sources[0].image);
        let mut first = CachedFrame::encode(&mut cache, REGION, Some(OWNER), &sources, pixels).unwrap();
        first.jpeg.clear();
        let hit = CachedFrame::encode(&mut cache, REGION, Some(OWNER), &sources, |_| panic!("re-encoded")).unwrap();
        assert_eq!(hit.jpeg, sources[0].image.data);
        assert_eq!((hit.width, hit.height, hit.owner), (3, 2, Some(OWNER)));
        drop(sources);
        assert!(weak.upgrade().is_none());
        assert!(!cache.unwrap().matches(REGION, Some(OWNER), &[source()]));
    }

    #[test]
    fn identity_geometry_and_layer_order_all_invalidate_the_cache() {
        let mut cache = None;
        let owner = Some(OWNER);
        let mut layers = [source(), source()];
        CachedFrame::encode(&mut cache, REGION, owner, &layers, pixels).unwrap();
        let entry = cache.unwrap();
        assert!(!entry.matches(REGION, None, &layers));
        assert!(!entry.matches(REGION, Some(TargetBinding { start_time: 2, ..OWNER }), &layers));
        assert!(!entry.matches([0., 0., 1., 1.], owner, &layers));
        assert!(!entry.matches(REGION, owner, &layers[..1]));
        layers.swap(0, 1);
        assert!(!entry.matches(REGION, owner, &layers));
        layers.swap(0, 1);
        layers[1].origin[1] = 0.1;
        assert!(!entry.matches(REGION, owner, &layers));
        layers[1].origin[1] = 0.;
        layers[0].keep[2] = 1.;
        assert!(!entry.matches(REGION, owner, &layers));
        layers[0].keep = REGION;
        assert!(entry.matches(REGION, owner, &layers));
        layers[0] = source();
        assert!(!entry.matches(REGION, owner, &layers));
    }

    #[test]
    fn a_private_mask_or_failed_encode_never_returns_old_pixels() {
        let mut cache = None;
        let mut layers = [source()];
        let full = CachedFrame::encode(&mut cache, REGION, None, &layers, pixels).unwrap();
        assert_eq!(full.jpeg[0], 65);
        layers[0].keep = [1., 0., 2., 2.];
        let masked = CachedFrame::encode(&mut cache, REGION, Some(OWNER), &layers, pixels).unwrap();
        assert_eq!(masked.jpeg, Bgra::black(3, 2).data);
        layers[0].keep = REGION;
        let failed = CachedFrame::encode(&mut cache, REGION, Some(OWNER), &layers, |_| Err("codec".into()));
        assert_eq!(failed.unwrap_err(), "codec");
        assert!(cache.is_none());
        assert!(CachedFrame::encode(&mut cache, REGION, Some(OWNER), &[], pixels).is_err());
    }
}
