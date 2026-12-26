//! Pure-slice RGB/RGBA gradient kernels with zero image codec bloat.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

type ColorStop = (f64, (f64, f64, f64));

const MAX_PIXELS: usize = 64_000_000;

fn validate_dims(w: i64, h: i64, channels: usize) -> PyResult<(usize, usize, usize)> {
    if w < 0 || h < 0 {
        return Err(PyValueError::new_err("image dimensions must be non-negative"));
    }
    let wu = w as usize;
    let hu = h as usize;
    let pixels = wu
        .checked_mul(hu)
        .ok_or_else(|| PyValueError::new_err("image dimensions overflow"))?;
    if pixels > MAX_PIXELS {
        return Err(PyValueError::new_err("image dimensions exceed safe limit"));
    }
    let nbytes = pixels
        .checked_mul(channels)
        .ok_or_else(|| PyValueError::new_err("image buffer size overflow"))?;
    Ok((wu, hu, nbytes))
}

/// Generate raw RGBA bytes matching `cogs/lastword.py:_create_metallic_gradient`.
#[pyfunction]
pub fn create_metallic_gradient<'py>(
    py: Python<'py>,
    w: i64,
    h: i64,
    stops: Vec<ColorStop>,
) -> PyResult<Bound<'py, PyBytes>> {
    let (wu, hu, nbytes) = validate_dims(w, h, 4)?;
    if nbytes == 0 || stops.len() < 2 {
        return Ok(PyBytes::new(py, &vec![0u8; nbytes]));
    }

    let buf = py.detach(move || {
        let mut out = vec![0u8; nbytes];
        let dx = wu.saturating_sub(1).max(1) as f64;
        let dy = hu.saturating_sub(1).max(1) as f64;
        let last_seg = stops.len() - 1;

        for y in 0..hu {
            let y_term = (y as f64 / dy) * 0.3;
            let row_off = y * wu * 4;
            for x in 0..wu {
                let t = ((x as f64 / dx) * 0.7 + y_term).clamp(0.0, 1.0);
                for i in 0..last_seg {
                    let (p0, c0) = stops[i];
                    let (p1, c1) = stops[i + 1];
                    if p0 <= t && t <= p1 {
                        let span = p1 - p0;
                        let ratio = if span == 0.0 { 0.0 } else { (t - p0) / span };
                        let r = (c0.0 + (c1.0 - c0.0) * ratio) as i64;
                        let g = (c0.1 + (c1.1 - c0.1) * ratio) as i64;
                        let b = (c0.2 + (c1.2 - c0.2) * ratio) as i64;
                        let px = row_off + x * 4;
                        out[px] = r.clamp(0, 255) as u8;
                        out[px + 1] = g.clamp(0, 255) as u8;
                        out[px + 2] = b.clamp(0, 255) as u8;
                        out[px + 3] = 255;
                        break;
                    }
                }
            }
        }
        out
    });

    Ok(PyBytes::new(py, &buf))
}

/// Generate raw RGB bytes matching `cogs/tiercard.py:_build_diagonal_gradient`.
#[pyfunction]
pub fn build_diagonal_gradient<'py>(
    py: Python<'py>,
    width: i64,
    height: i64,
    c_top: (u8, u8, u8),
    c_mid: (u8, u8, u8),
    c_bot: (u8, u8, u8),
) -> PyResult<Bound<'py, PyBytes>> {
    let (wu, hu, nbytes) = validate_dims(width, height, 3)?;
    if nbytes == 0 {
        return Ok(PyBytes::new(py, &[]));
    }

    let buf = py.detach(move || {
        const LUT_SIZE: usize = 1024;
        let mut lut = [[0u8; 3]; LUT_SIZE + 1];
        for (idx, slot) in lut.iter_mut().enumerate() {
            let t = (idx as f64 / LUT_SIZE as f64).powf(2.2);
            let (r, g, b) = if t < 0.35 {
                let u = t / 0.35;
                let one_u = 1.0 - u;
                (
                    (one_u * c_top.0 as f64 + u * c_mid.0 as f64) as i64,
                    (one_u * c_top.1 as f64 + u * c_mid.1 as f64) as i64,
                    (one_u * c_top.2 as f64 + u * c_mid.2 as f64) as i64,
                )
            } else {
                let u = ((t - 0.35) / 0.65).min(1.0);
                let one_u = 1.0 - u;
                (
                    (one_u * c_mid.0 as f64 + u * c_bot.0 as f64) as i64,
                    (one_u * c_mid.1 as f64 + u * c_bot.1 as f64) as i64,
                    (one_u * c_mid.2 as f64 + u * c_bot.2 as f64) as i64,
                )
            };
            *slot = [
                r.clamp(0, 255) as u8,
                g.clamp(0, 255) as u8,
                b.clamp(0, 255) as u8,
            ];
        }

        let denom_x = wu.saturating_sub(1).max(1) as f64;
        let denom_y = hu.saturating_sub(1).max(1) as f64;
        let xs: Vec<f64> = (0..wu).map(|x| x as f64 / denom_x * 0.5).collect();
        let mut out = vec![0u8; nbytes];

        for y in 0..hu {
            let yh = y as f64 / denom_y * 0.5;
            let row_off = y * wu * 3;
            for (x, &xh) in xs.iter().enumerate() {
                let lut_idx = (((xh + yh) * LUT_SIZE as f64) as usize).min(LUT_SIZE);
                let rgb = lut[lut_idx];
                let px = row_off + x * 3;
                out[px] = rgb[0];
                out[px + 1] = rgb[1];
                out[px + 2] = rgb[2];
            }
        }
        out
    });

    Ok(PyBytes::new(py, &buf))
}
