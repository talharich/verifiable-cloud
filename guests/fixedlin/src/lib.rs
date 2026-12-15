//! Fixed-point linear model for zkVM guests (no_std, no alloc, no floats).
//!
//! Numbers are Q16.16: a raw `i32` scaled by 2^16, so `1.0 == 65536`.
//! A model is `score = dot(weights, features) + bias`, and the decision is
//! `score >= threshold`. `WideLinearModel` instead keeps the exact score at scale 2^32
//! (`dot_wide + bias_s2 >= 0`), for models exported with the bias at 2^32 (the fraud model). Weights, bias and threshold are always passed in (read from guest
//! input); nothing is hard-coded here. Real weights will come from Eisha.
//!
//! Arithmetic rules (they must be identical on every machine, so they are fixed here):
//! - the dot product accumulates exact products in i128 (scale 2^32), then shifts right by 16
//!   once at the end. Shift is arithmetic, i.e. rounds toward negative infinity (floor).
//! - adding the bias and the final conversion to Q16.16 saturate at i32::MIN / i32::MAX.

#![no_std]

pub const FRAC_BITS: u32 = 16;
pub const ONE_RAW: i32 = 1 << FRAC_BITS;

/// A Q16.16 fixed-point number.
#[repr(transparent)]
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Default)]
pub struct Fx(pub i32);

impl Fx {
    pub const ZERO: Fx = Fx(0);
    pub const ONE: Fx = Fx(ONE_RAW);
    pub const MAX: Fx = Fx(i32::MAX);
    pub const MIN: Fx = Fx(i32::MIN);

    pub const fn from_raw(raw: i32) -> Fx {
        Fx(raw)
    }

    pub const fn raw(self) -> i32 {
        self.0
    }

    /// Whole number -> Fx, saturating.
    pub fn from_int(n: i32) -> Fx {
        Fx(saturate((n as i64) << FRAC_BITS))
    }

    /// Reinterpret raw guest input (e.g. a `Vec<i32>` read with `env::read`) as Fx values.
    pub fn slice_from_raw(raw: &[i32]) -> &[Fx] {
        // SAFETY: Fx is repr(transparent) over i32, so the layouts are identical.
        unsafe { core::slice::from_raw_parts(raw.as_ptr() as *const Fx, raw.len()) }
    }

    pub fn saturating_add(self, o: Fx) -> Fx {
        Fx(self.0.saturating_add(o.0))
    }

    /// Fixed-point multiply: exact product, then floor-shift by 16, saturating.
    pub fn saturating_mul(self, o: Fx) -> Fx {
        Fx(saturate(((self.0 as i64) * (o.0 as i64)) >> FRAC_BITS))
    }
}

fn saturate(v: i64) -> i32 {
    v.clamp(i32::MIN as i64, i32::MAX as i64) as i32
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    /// weights and features have different lengths.
    LengthMismatch { weights: usize, features: usize },
}

/// Exact dot product of two Q16.16 vectors at scale 2^32 (Q16 x Q16): no rounding, no saturation.
pub fn dot_wide(w: &[Fx], x: &[Fx]) -> Result<i128, Error> {
    if w.len() != x.len() {
        return Err(Error::LengthMismatch { weights: w.len(), features: x.len() });
    }
    // Each product fits in i64 (|i32*i32| < 2^62); i128 makes the sum of any length safe.
    Ok(w.iter().zip(x).map(|(a, b)| (a.0 as i64 * b.0 as i64) as i128).sum())
}

/// Dot product of two Q16.16 vectors, returned as Q16.16 (saturating).
pub fn dot(w: &[Fx], x: &[Fx]) -> Result<Fx, Error> {
    let shifted = dot_wide(w, x)? >> FRAC_BITS;
    Ok(Fx(shifted.clamp(i32::MIN as i128, i32::MAX as i128) as i32))
}

/// A linear model with Q16.16 weights and a bias at scale 2^32 (the scale of `dot_wide`), decided
/// exactly: `dot_wide(weights, features) + bias_s2 >= 0`. This is the export format of the fraud
/// model (guests/fraud/weights.json: "fraud if dot(weights, round(x*2^16)) + bias_s2 >= 0"); a bias at
/// 2^32 does not fit in an Fx and rounding it to Q16 could flip verdicts near the boundary.
#[derive(Clone, Copy, Debug)]
pub struct WideLinearModel<'a> {
    pub weights: &'a [Fx],
    pub bias_s2: i64,
}

impl<'a> WideLinearModel<'a> {
    pub fn new(weights: &'a [Fx], bias_s2: i64) -> Self {
        Self { weights, bias_s2 }
    }

    /// Exact score at scale 2^32.
    pub fn score_s2(&self, features: &[Fx]) -> Result<i128, Error> {
        Ok(dot_wide(self.weights, features)? + self.bias_s2 as i128)
    }

    /// True when the exact score is >= 0.
    pub fn is_positive(&self, features: &[Fx]) -> Result<bool, Error> {
        Ok(self.score_s2(features)? >= 0)
    }
}

/// A linear model whose parameters live in the caller's memory (e.g. read from guest input).
#[derive(Clone, Copy, Debug)]
pub struct LinearModel<'a> {
    pub weights: &'a [Fx],
    pub bias: Fx,
    pub threshold: Fx,
}

impl<'a> LinearModel<'a> {
    pub fn new(weights: &'a [Fx], bias: Fx, threshold: Fx) -> Self {
        Self { weights, bias, threshold }
    }

    /// `dot(weights, features) + bias`, saturating.
    pub fn score(&self, features: &[Fx]) -> Result<Fx, Error> {
        Ok(dot(self.weights, features)?.saturating_add(self.bias))
    }

    /// True when `score >= threshold`. What "above threshold" means (flag / reject) is up to
    /// the guest that uses the model.
    pub fn exceeds_threshold(&self, features: &[Fx]) -> Result<bool, Error> {
        Ok(self.score(features)? >= self.threshold)
    }
}

// Tests use tiny hand-computed examples only, to check the arithmetic. They are not results.
#[cfg(test)]
mod tests {
    use super::*;

    const HALF: i32 = ONE_RAW / 2; // 0.5  = 32768
    const QUARTER: i32 = ONE_RAW / 4; // 0.25 = 16384

    #[test]
    fn constants() {
        assert_eq!(Fx::ONE.raw(), 65536);
        assert_eq!(Fx::from_int(3).raw(), 3 * 65536);
        assert_eq!(Fx::from_int(-2).raw(), -131072);
    }

    #[test]
    fn mul_by_hand() {
        // 1.5 * 2.0 = 3.0
        assert_eq!(Fx(ONE_RAW + HALF).saturating_mul(Fx::from_int(2)), Fx::from_int(3));
        // 0.5 * 0.5 = 0.25
        assert_eq!(Fx(HALF).saturating_mul(Fx(HALF)), Fx(QUARTER));
        // smallest positive * smallest negative: (1 * -1) >> 16 = floor(-1/65536) = -1
        assert_eq!(Fx(1).saturating_mul(Fx(-1)), Fx(-1));
        // and positive tiny product floors to 0
        assert_eq!(Fx(1).saturating_mul(Fx(1)), Fx(0));
    }

    #[test]
    fn dot_and_score_by_hand() {
        // w = [1.5, -2.0], x = [2.0, 0.25], bias = 0.5
        // dot = 1.5*2.0 + (-2.0)*0.25 = 3.0 - 0.5 = 2.5 ; score = 2.5 + 0.5 = 3.0
        let w = [Fx(ONE_RAW + HALF), Fx::from_int(-2)];
        let x = [Fx::from_int(2), Fx(QUARTER)];
        assert_eq!(dot(&w, &x).unwrap(), Fx(2 * ONE_RAW + HALF));
        let m = LinearModel::new(&w, Fx(HALF), Fx::from_int(3));
        assert_eq!(m.score(&x).unwrap(), Fx::from_int(3));
        // score == threshold -> exceeds (>=)
        assert!(m.exceeds_threshold(&x).unwrap());
        // threshold one raw step higher -> does not exceed
        let m2 = LinearModel::new(&w, Fx(HALF), Fx(3 * ONE_RAW + 1));
        assert!(!m2.exceeds_threshold(&x).unwrap());
    }

    #[test]
    fn dot_floors_once_at_the_end() {
        // Two products of 0.5 raw-units each would each floor to 0 if shifted separately;
        // summed first they make exactly 1 raw unit: (32768*1 + 32768*1) >> 16 = 1.
        assert_eq!(dot(&[Fx(HALF), Fx(HALF)], &[Fx(1), Fx(1)]).unwrap(), Fx(1));
    }

    #[test]
    fn saturation() {
        let big = [Fx::MAX, Fx::MAX];
        assert_eq!(dot(&big, &big).unwrap(), Fx::MAX);
        assert_eq!(Fx::MAX.saturating_add(Fx::ONE), Fx::MAX);
        assert_eq!(Fx::MIN.saturating_add(Fx(-1)), Fx::MIN);
        assert_eq!(Fx::from_int(i32::MAX), Fx::MAX);
    }

    #[test]
    fn length_mismatch() {
        assert_eq!(
            dot(&[Fx::ONE], &[Fx::ONE, Fx::ONE]),
            Err(Error::LengthMismatch { weights: 1, features: 2 })
        );
    }

    #[test]
    fn wide_model_is_exact_at_the_boundary() {
        // w = [1.5, -2.0], x = [2.0, 0.25]: dot = 2.5 = 2.5 * 2^32 at scale 2^32, exactly.
        let w = [Fx(ONE_RAW + HALF), Fx::from_int(-2)];
        let x = [Fx::from_int(2), Fx(QUARTER)];
        assert_eq!(dot_wide(&w, &x).unwrap(), 5 << 31);
        // bias exactly -2.5: score 0 -> positive (>=); one 2^-32 step lower -> not positive.
        assert!(WideLinearModel::new(&w, -(5 << 31)).is_positive(&x).unwrap());
        assert!(!WideLinearModel::new(&w, -(5 << 31) - 1).is_positive(&x).unwrap());
        // 1 raw unit * 1 raw unit = 1 at scale 2^32: kept by dot_wide, floored away by dot.
        assert_eq!(dot_wide(&[Fx(1)], &[Fx(1)]).unwrap(), 1);
        assert_eq!(dot(&[Fx(1)], &[Fx(1)]).unwrap(), Fx(0));
        // no saturation: MAX * MAX twice is far beyond i64.
        assert_eq!(dot_wide(&[Fx::MAX, Fx::MAX], &[Fx::MAX, Fx::MAX]).unwrap(), 2 * (i32::MAX as i128).pow(2));
        assert_eq!(WideLinearModel::new(&w, 0).score_s2(&[Fx::ONE]), Err(Error::LengthMismatch { weights: 2, features: 1 }));
    }

    #[test]
    fn raw_input_view() {
        let raw = [ONE_RAW, -ONE_RAW];
        assert_eq!(Fx::slice_from_raw(&raw), &[Fx::ONE, Fx::from_int(-1)]);
    }
}
