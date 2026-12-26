//! Memory-mapped sorted word index and Word Bomb n-gram bucket tables.
//!
//! Binary layout (`.idx`, little-endian, 128-byte header):
//! - `[0..8]`     magic: `b"NXWIDX01"`
//! - `[8..12]`    version: `u32` (1)
//! - `[12..16]`   flags: `u32` (bit 0 = has non-ASCII alphabetic word; skips precomputed bomb tables)
//! - `[16..20]`   word_count: `u32`
//! - `[20..24]`   short_count: `u32` (words with char length < 2, sorted before >=2-char words)
//! - `[24..28]`   p2_count: `u32`
//! - `[28..32]`   bomb_max_per_frag: `u32` (60)
//! - `[32..36]`   bomb_min_word_len: `u32` (3)
//! - `[36..40]`   bomb2_count: `u32`
//! - `[40..44]`   bomb3_count: `u32`
//! - `[44..48]`   body_crc32: `u32` (IEEE CRC32 of bytes `[128..total_len]`)
//! - `[48..56]`   total_len: `u64`
//! - `[56..64]`   word_offsets_off: `u64` (`(word_count + 1) * 4` bytes)
//! - `[64..72]`   words_blob_off: `u64`
//! - `[72..80]`   words_blob_len: `u64`
//! - `[80..88]`   p2_table_off: `u64` (`p2_count * 20` bytes: `[u8; 8], len: u8, pad: [u8; 3], start: u32, end: u32`)
//! - `[88..96]`   bomb2_table_off: `u64` (`bomb2_count * 12` bytes: `[u8; 2], pad: u16, start: u32, len: u32`)
//! - `[96..104]`  bomb3_table_off: `u64` (`bomb3_count * 12` bytes: `[u8; 3], pad: u8, start: u32, len: u32`)
//! - `[104..112]` bomb_ids_off: `u64` (`bomb_ids_count * 4` bytes)
//! - `[112..116]` bomb_ids_count: `u32`
//! - `[116..128]` reserved: zeros
//!
//! All mmap reads use bounds-checked `.get()` + `from_le_bytes()` (zero unaligned casts).

use memmap2::Mmap;
use pyo3::exceptions::{PyFileNotFoundError, PyKeyError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet, PyList, PySet, PyString, PyTuple};
use std::borrow::Cow;
use std::cmp::Ordering;
use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::{ErrorKind, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering as AtomicOrdering};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

const MAGIC: &[u8; 8] = b"NXWIDX01";
const FORMAT_VERSION: u32 = 1;
const FLAG_HAS_NON_ASCII_ALPHA: u32 = 1;
const HEADER_SIZE: usize = 128;
const P2_REC_SIZE: usize = 20;
const BOMB_REC_SIZE: usize = 12;
const DEFAULT_BOMB_MAX: u32 = 60;
const DEFAULT_BOMB_MIN_LEN: u32 = 3;

static TMP_COUNTER: AtomicU64 = AtomicU64::new(0);

const CRC32_TABLE: [u32; 256] = {
    let mut table = [0u32; 256];
    let mut i = 0;
    while i < 256 {
        let mut c = i as u32;
        let mut j = 0;
        while j < 8 {
            if (c & 1) != 0 {
                c = 0xEDB8_8320 ^ (c >> 1);
            } else {
                c >>= 1;
            }
            j += 1;
        }
        table[i] = c;
        i += 1;
    }
    table
};

fn crc32(data: &[u8]) -> u32 {
    let mut crc = 0xFFFF_FFFFu32;
    for &b in data {
        let idx = ((crc ^ b as u32) & 0xFF) as usize;
        crc = CRC32_TABLE[idx] ^ (crc >> 8);
    }
    !crc
}

#[inline]
fn is_py_whitespace(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\x0b' | '\x1c' | '\x1d' | '\x1e' | '\x1f')
}

#[inline]
fn normalize_word(s: &str) -> Cow<'_, str> {
    let trimmed = s.trim_matches(is_py_whitespace);
    if trimmed.is_ascii() {
        if trimmed.bytes().any(|b| b.is_ascii_uppercase()) {
            Cow::Owned(trimmed.to_ascii_lowercase())
        } else {
            Cow::Borrowed(trimmed)
        }
    } else {
        Cow::Owned(trimmed.to_lowercase())
    }
}

#[inline]
fn char_len(s: &str) -> usize {
    if s.is_ascii() {
        s.len()
    } else {
        s.chars().count()
    }
}

#[inline]
fn is_py_alpha(s: &str) -> bool {
    if s.is_ascii() {
        !s.is_empty() && s.bytes().all(|b| b.is_ascii_alphabetic())
    } else {
        !s.is_empty() && s.chars().all(|c| c.is_alphabetic())
    }
}

#[inline]
fn prefix2_bytes(s: &str) -> &[u8] {
    let mut iter = s.char_indices();
    let _ = iter.next();
    let _ = iter.next();
    match iter.next() {
        Some((byte_idx, _)) => &s.as_bytes()[..byte_idx],
        None => s.as_bytes(),
    }
}

#[inline]
fn read_u32(buf: &[u8], off: usize) -> PyResult<u32> {
    let end = off
        .checked_add(4)
        .ok_or_else(|| PyValueError::new_err("index offset overflow"))?;
    let slice = buf
        .get(off..end)
        .ok_or_else(|| PyValueError::new_err("corrupt word index: truncated u32"))?;
    Ok(u32::from_le_bytes([slice[0], slice[1], slice[2], slice[3]]))
}

#[inline]
fn read_u64(buf: &[u8], off: usize) -> PyResult<u64> {
    let end = off
        .checked_add(8)
        .ok_or_else(|| PyValueError::new_err("index offset overflow"))?;
    let slice = buf
        .get(off..end)
        .ok_or_else(|| PyValueError::new_err("corrupt word index: truncated u64"))?;
    Ok(u64::from_le_bytes([
        slice[0], slice[1], slice[2], slice[3], slice[4], slice[5], slice[6], slice[7],
    ]))
}

fn check_section(file_len: usize, off_u64: u64, count: usize, elem_size: usize) -> PyResult<usize> {
    let off = usize::try_from(off_u64)
        .map_err(|_| PyValueError::new_err("corrupt word index: section offset overflow"))?;
    let byte_len = count
        .checked_mul(elem_size)
        .ok_or_else(|| PyValueError::new_err("corrupt word index: section size overflow"))?;
    let end = off
        .checked_add(byte_len)
        .ok_or_else(|| PyValueError::new_err("corrupt word index: section end overflow"))?;
    if off < HEADER_SIZE || end > file_len {
        return Err(PyValueError::new_err(
            "corrupt word index: section out of bounds",
        ));
    }
    Ok(off)
}

fn io_err_to_py(err: std::io::Error, path: &str) -> PyErr {
    if err.kind() == ErrorKind::NotFound {
        PyFileNotFoundError::new_err(format!("{err}: {path}"))
    } else {
        PyOSError::new_err(format!("{err}: {path}"))
    }
}

struct BuildStats {
    words: usize,
    short_words: usize,
    p2_buckets: usize,
    bomb2_buckets: usize,
    bomb3_buckets: usize,
    bytes: usize,
}

fn build_index_inner(txt_path: &str, out_idx_path: &str) -> PyResult<BuildStats> {
    let raw = fs::read_to_string(txt_path).map_err(|e| match e.kind() {
        ErrorKind::InvalidData => PyValueError::new_err(format!("invalid UTF-8 in {txt_path}: {e}")),
        _ => io_err_to_py(e, txt_path),
    })?;

    let mut short_words: Vec<Cow<'_, str>> = Vec::new();
    let mut long_words: Vec<Cow<'_, str>> = Vec::new();

    for line in raw.split(['\n', '\r']) {
        let w = normalize_word(line);
        if w.is_empty() {
            continue;
        }
        if char_len(&w) < 2 {
            short_words.push(w);
        } else {
            long_words.push(w);
        }
    }

    short_words.sort_unstable();
    short_words.dedup();
    long_words.sort_unstable();
    long_words.dedup();

    let short_count = short_words.len();
    let word_count = short_count
        .checked_add(long_words.len())
        .ok_or_else(|| PyValueError::new_err("too many words"))?;
    if word_count > u32::MAX as usize {
        return Err(PyValueError::new_err("word count exceeds u32 limit"));
    }

    let mut words_blob: Vec<u8> = Vec::with_capacity(raw.len());
    let mut word_offsets: Vec<u32> = Vec::with_capacity(word_count + 1);
    let mut has_non_ascii_alpha = false;

    for w in short_words.iter().chain(long_words.iter()) {
        let off = u32::try_from(words_blob.len())
            .map_err(|_| PyValueError::new_err("words blob exceeds 4 GiB"))?;
        word_offsets.push(off);
        words_blob.extend_from_slice(w.as_bytes());
        if !w.is_ascii() && is_py_alpha(w) {
            has_non_ascii_alpha = true;
        }
    }
    let end_off = u32::try_from(words_blob.len())
        .map_err(|_| PyValueError::new_err("words blob exceeds 4 GiB"))?;
    word_offsets.push(end_off);

    // Build 2-char prefix table over contiguous sorted long_words.
    let mut p2_records: Vec<u8> = Vec::new();
    let mut p2_count: usize = 0;
    if !long_words.is_empty() {
        let mut group_start = 0usize;
        let mut cur_p2 = prefix2_bytes(&long_words[0]);
        for (i, w) in long_words.iter().enumerate().skip(1) {
            let p2 = prefix2_bytes(w);
            if p2 != cur_p2 {
                if cur_p2.len() > 8 {
                    return Err(PyValueError::new_err("2-char UTF-8 prefix exceeds 8 bytes"));
                }
                let mut rec = [0u8; P2_REC_SIZE];
                rec[..cur_p2.len()].copy_from_slice(cur_p2);
                rec[8] = cur_p2.len() as u8;
                rec[12..16].copy_from_slice(&((short_count + group_start) as u32).to_le_bytes());
                rec[16..20].copy_from_slice(&((short_count + i) as u32).to_le_bytes());
                p2_records.extend_from_slice(&rec);
                p2_count += 1;
                group_start = i;
                cur_p2 = p2;
            }
        }
        if cur_p2.len() > 8 {
            return Err(PyValueError::new_err("2-char UTF-8 prefix exceeds 8 bytes"));
        }
        let mut rec = [0u8; P2_REC_SIZE];
        rec[..cur_p2.len()].copy_from_slice(cur_p2);
        rec[8] = cur_p2.len() as u8;
        rec[12..16].copy_from_slice(&((short_count + group_start) as u32).to_le_bytes());
        rec[16..20].copy_from_slice(&(word_count as u32).to_le_bytes());
        p2_records.extend_from_slice(&rec);
        p2_count += 1;
    }

    // Precompute Word Bomb 2-char and 3-char tables for ASCII-alpha corpora.
    let mut bomb2_records: Vec<u8> = Vec::new();
    let mut bomb3_records: Vec<u8> = Vec::new();
    let mut bomb_ids: Vec<u32> = Vec::new();
    let mut bomb2_count: usize = 0;
    let mut bomb3_count: usize = 0;
    let flags = if has_non_ascii_alpha {
        FLAG_HAS_NON_ASCII_ALPHA
    } else {
        0
    };

    if !has_non_ascii_alpha {
        let max_per = DEFAULT_BOMB_MAX as usize;
        let min_len = DEFAULT_BOMB_MIN_LEN as usize;
        let mut two: Vec<Vec<u32>> = vec![Vec::new(); 26 * 26];
        let mut three: Vec<Vec<u32>> = vec![Vec::new(); 26 * 26 * 26];
        let mut seen_two = vec![0u32; 26 * 26];
        let mut seen_three = vec![0u32; 26 * 26 * 26];
        let mut gen: u32 = 0;

        for (offset, w) in long_words.iter().enumerate() {
            let b = w.as_bytes();
            if b.len() < min_len || !b.iter().all(|ch| ch.is_ascii_lowercase()) {
                continue;
            }
            let word_id = (short_count + offset) as u32;
            gen = gen.wrapping_add(1);
            if gen == 0 {
                seen_two.fill(0);
                seen_three.fill(0);
                gen = 1;
            }
            for i in 0..(b.len() - 1) {
                let idx = (b[i] - b'a') as usize * 26 + (b[i + 1] - b'a') as usize;
                if seen_two[idx] != gen {
                    seen_two[idx] = gen;
                    let bucket = &mut two[idx];
                    if bucket.len() < max_per {
                        bucket.push(word_id);
                    }
                }
            }
            if b.len() >= 3 {
                for i in 0..(b.len() - 2) {
                    let idx = ((b[i] - b'a') as usize * 26 + (b[i + 1] - b'a') as usize) * 26
                        + (b[i + 2] - b'a') as usize;
                    if seen_three[idx] != gen {
                        seen_three[idx] = gen;
                        let bucket = &mut three[idx];
                        if bucket.len() < max_per {
                            bucket.push(word_id);
                        }
                    }
                }
            }
        }

        for (idx, bucket) in two.iter().enumerate() {
            if bucket.is_empty() {
                continue;
            }
            let start_pos = u32::try_from(bomb_ids.len())
                .map_err(|_| PyValueError::new_err("bomb ids exceed u32 limit"))?;
            bomb_ids.extend_from_slice(bucket);
            let mut rec = [0u8; BOMB_REC_SIZE];
            rec[0] = b'a' + (idx / 26) as u8;
            rec[1] = b'a' + (idx % 26) as u8;
            rec[4..8].copy_from_slice(&start_pos.to_le_bytes());
            rec[8..12].copy_from_slice(&(bucket.len() as u32).to_le_bytes());
            bomb2_records.extend_from_slice(&rec);
            bomb2_count += 1;
        }
        for (idx, bucket) in three.iter().enumerate() {
            if bucket.is_empty() {
                continue;
            }
            let start_pos = u32::try_from(bomb_ids.len())
                .map_err(|_| PyValueError::new_err("bomb ids exceed u32 limit"))?;
            bomb_ids.extend_from_slice(bucket);
            let mut rec = [0u8; BOMB_REC_SIZE];
            let a = idx / (26 * 26);
            let rem = idx % (26 * 26);
            rec[0] = b'a' + a as u8;
            rec[1] = b'a' + (rem / 26) as u8;
            rec[2] = b'a' + (rem % 26) as u8;
            rec[4..8].copy_from_slice(&start_pos.to_le_bytes());
            rec[8..12].copy_from_slice(&(bucket.len() as u32).to_le_bytes());
            bomb3_records.extend_from_slice(&rec);
            bomb3_count += 1;
        }
    }

    let bomb_ids_count = bomb_ids.len();

    // Assemble body sequentially (offsets are naturally 4-byte aligned where needed).
    let word_offsets_off = HEADER_SIZE as u64;
    let words_blob_off = word_offsets_off + (word_offsets.len() * 4) as u64;
    let words_blob_len = words_blob.len() as u64;
    let mut p2_table_off = words_blob_off + words_blob_len;
    // Pad to 4-byte alignment before p2_table, bomb2, bomb3, bomb_ids.
    let p2_pad = ((4 - (p2_table_off % 4)) % 4) as usize;
    p2_table_off += p2_pad as u64;
    let bomb2_table_off = p2_table_off + p2_records.len() as u64;
    let bomb3_table_off = bomb2_table_off + bomb2_records.len() as u64;
    let bomb_ids_off = bomb3_table_off + bomb3_records.len() as u64;
    let total_len = bomb_ids_off + (bomb_ids_count * 4) as u64;

    let body_len = usize::try_from(total_len - HEADER_SIZE as u64)
        .map_err(|_| PyValueError::new_err("index file too large"))?;
    let mut body = Vec::with_capacity(body_len);
    for &off in &word_offsets {
        body.extend_from_slice(&off.to_le_bytes());
    }
    body.extend_from_slice(&words_blob);
    body.resize(body.len() + p2_pad, 0);
    body.extend_from_slice(&p2_records);
    body.extend_from_slice(&bomb2_records);
    body.extend_from_slice(&bomb3_records);
    for &id in &bomb_ids {
        body.extend_from_slice(&id.to_le_bytes());
    }
    debug_assert_eq!(body.len(), body_len);

    let body_crc = crc32(&body);
    let mut header = [0u8; HEADER_SIZE];
    header[0..8].copy_from_slice(MAGIC);
    header[8..12].copy_from_slice(&FORMAT_VERSION.to_le_bytes());
    header[12..16].copy_from_slice(&flags.to_le_bytes());
    header[16..20].copy_from_slice(&(word_count as u32).to_le_bytes());
    header[20..24].copy_from_slice(&(short_count as u32).to_le_bytes());
    header[24..28].copy_from_slice(&(p2_count as u32).to_le_bytes());
    header[28..32].copy_from_slice(&DEFAULT_BOMB_MAX.to_le_bytes());
    header[32..36].copy_from_slice(&DEFAULT_BOMB_MIN_LEN.to_le_bytes());
    header[36..40].copy_from_slice(&(bomb2_count as u32).to_le_bytes());
    header[40..44].copy_from_slice(&(bomb3_count as u32).to_le_bytes());
    header[44..48].copy_from_slice(&body_crc.to_le_bytes());
    header[48..56].copy_from_slice(&total_len.to_le_bytes());
    header[56..64].copy_from_slice(&word_offsets_off.to_le_bytes());
    header[64..72].copy_from_slice(&words_blob_off.to_le_bytes());
    header[72..80].copy_from_slice(&words_blob_len.to_le_bytes());
    header[80..88].copy_from_slice(&p2_table_off.to_le_bytes());
    header[88..96].copy_from_slice(&bomb2_table_off.to_le_bytes());
    header[96..104].copy_from_slice(&bomb3_table_off.to_le_bytes());
    header[104..112].copy_from_slice(&bomb_ids_off.to_le_bytes());
    header[112..116].copy_from_slice(&(bomb_ids_count as u32).to_le_bytes());

    let out_path = Path::new(out_idx_path);
    if let Some(parent) = out_path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent).map_err(|e| io_err_to_py(e, out_idx_path))?;
        }
    }
    let tmp_path = temp_sibling_path(out_path);
    let write_res = (|| -> std::io::Result<()> {
        let mut f = File::create(&tmp_path)?;
        f.write_all(&header)?;
        f.write_all(&body)?;
        f.sync_all()?;
        drop(f);
        fs::rename(&tmp_path, out_path)?;
        Ok(())
    })();
    if let Err(err) = write_res {
        let _ = fs::remove_file(&tmp_path);
        return Err(io_err_to_py(err, out_idx_path));
    }

    Ok(BuildStats {
        words: word_count,
        short_words: short_count,
        p2_buckets: p2_count,
        bomb2_buckets: bomb2_count,
        bomb3_buckets: bomb3_count,
        bytes: total_len as usize,
    })
}

fn temp_sibling_path(target: &Path) -> PathBuf {
    let fname = target
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("words.idx");
    let pid = std::process::id();
    let seq = TMP_COUNTER.fetch_add(1, AtomicOrdering::Relaxed);
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let tmp_name = format!(".{fname}.{pid}.{seq}.{nanos}.tmp");
    match target.parent() {
        Some(parent) if !parent.as_os_str().is_empty() => parent.join(tmp_name),
        _ => PathBuf::from(tmp_name),
    }
}

/// Atomically compile a UTF-8 wordlist into a compact binary `.idx` file.
#[pyfunction]
pub fn build_word_index_file<'py>(
    py: Python<'py>,
    txt_path: &str,
    out_idx_path: &str,
) -> PyResult<Bound<'py, PyDict>> {
    let txt = txt_path.to_owned();
    let out = out_idx_path.to_owned();
    let stats = py.detach(move || build_index_inner(&txt, &out))?;
    let dict = PyDict::new(py);
    dict.set_item("words", stats.words)?;
    dict.set_item("short_words", stats.short_words)?;
    dict.set_item("p2_buckets", stats.p2_buckets)?;
    dict.set_item("bomb2_buckets", stats.bomb2_buckets)?;
    dict.set_item("bomb3_buckets", stats.bomb3_buckets)?;
    dict.set_item("bytes", stats.bytes)?;
    Ok(dict)
}

struct IndexInner {
    path: String,
    mmap: Mmap,
    flags: u32,
    word_count: usize,
    short_count: usize,
    p2_count: usize,
    bomb_max_per_frag: usize,
    bomb_min_word_len: usize,
    bomb2_count: usize,
    bomb3_count: usize,
    bomb_ids_count: usize,
    word_offsets_off: usize,
    words_blob_off: usize,
    words_blob_len: usize,
    p2_table_off: usize,
    bomb2_table_off: usize,
    bomb3_table_off: usize,
    bomb_ids_off: usize,
    prefix1_counts: [usize; 26],
}

impl IndexInner {
    fn open(idx_path: &str) -> PyResult<Self> {
        let file = File::open(idx_path).map_err(|e| io_err_to_py(e, idx_path))?;
        let meta = file.metadata().map_err(|e| io_err_to_py(e, idx_path))?;
        if meta.len() < HEADER_SIZE as u64 {
            return Err(PyValueError::new_err(
                "corrupt word index: file shorter than header",
            ));
        }
        // SAFETY: Files are written atomically via temp file + rename and never mutated in place.
        let mmap = unsafe { Mmap::map(&file) }.map_err(|e| io_err_to_py(e, idx_path))?;
        let buf = &mmap[..];
        if buf.len() < HEADER_SIZE {
            return Err(PyValueError::new_err("corrupt word index: truncated header"));
        }
        if &buf[0..8] != MAGIC {
            return Err(PyValueError::new_err("corrupt word index: bad magic"));
        }
        let version = read_u32(buf, 8)?;
        if version != FORMAT_VERSION {
            return Err(PyValueError::new_err(format!(
                "unsupported word index version: {version}"
            )));
        }
        let flags = read_u32(buf, 12)?;
        let word_count = read_u32(buf, 16)? as usize;
        let short_count = read_u32(buf, 20)? as usize;
        let p2_count = read_u32(buf, 24)? as usize;
        let bomb_max_per_frag = read_u32(buf, 28)? as usize;
        let bomb_min_word_len = read_u32(buf, 32)? as usize;
        let bomb2_count = read_u32(buf, 36)? as usize;
        let bomb3_count = read_u32(buf, 40)? as usize;
        let expected_crc = read_u32(buf, 44)?;
        let total_len = read_u64(buf, 48)?;
        if total_len != buf.len() as u64 {
            return Err(PyValueError::new_err(
                "corrupt word index: length mismatch",
            ));
        }
        if short_count > word_count {
            return Err(PyValueError::new_err(
                "corrupt word index: short_count exceeds word_count",
            ));
        }
        let word_offsets_count = word_count
            .checked_add(1)
            .ok_or_else(|| PyValueError::new_err("corrupt word index: word_count overflow"))?;
        let word_offsets_off = check_section(buf.len(), read_u64(buf, 56)?, word_offsets_count, 4)?;
        let words_blob_len_u64 = read_u64(buf, 72)?;
        let words_blob_len = usize::try_from(words_blob_len_u64)
            .map_err(|_| PyValueError::new_err("corrupt word index: words blob overflow"))?;
        let words_blob_off = check_section(buf.len(), read_u64(buf, 64)?, words_blob_len, 1)?;
        let p2_table_off = check_section(buf.len(), read_u64(buf, 80)?, p2_count, P2_REC_SIZE)?;
        let bomb2_table_off =
            check_section(buf.len(), read_u64(buf, 88)?, bomb2_count, BOMB_REC_SIZE)?;
        let bomb3_table_off =
            check_section(buf.len(), read_u64(buf, 96)?, bomb3_count, BOMB_REC_SIZE)?;
        let bomb_ids_count = read_u32(buf, 112)? as usize;
        let bomb_ids_off = check_section(buf.len(), read_u64(buf, 104)?, bomb_ids_count, 4)?;

        let actual_crc = crc32(&buf[HEADER_SIZE..]);
        if actual_crc != expected_crc {
            return Err(PyValueError::new_err(
                "corrupt word index: checksum mismatch",
            ));
        }

        let mut inner = Self {
            path: idx_path.to_owned(),
            mmap,
            flags,
            word_count,
            short_count,
            p2_count,
            bomb_max_per_frag,
            bomb_min_word_len,
            bomb2_count,
            bomb3_count,
            bomb_ids_count,
            word_offsets_off,
            words_blob_off,
            words_blob_len,
            p2_table_off,
            bomb2_table_off,
            bomb3_table_off,
            bomb_ids_off,
            prefix1_counts: [0; 26],
        };

        // Validate final word offset & p2 ranges, and precompute ASCII 1-char counts (min_len=3).
        let final_off = read_u32(&inner.mmap, inner.word_offsets_off + word_count * 4)? as usize;
        if final_off > inner.words_blob_len {
            return Err(PyValueError::new_err(
                "corrupt word index: final word offset out of bounds",
            ));
        }
        let mut prefix1_counts = [0usize; 26];
        for i in 0..inner.p2_count {
            let (p2, start, end) = inner.p2_entry(i)?;
            if start < inner.short_count || start > end || end > inner.word_count {
                return Err(PyValueError::new_err(
                    "corrupt word index: p2 range out of bounds",
                ));
            }
            if let Some(&first) = p2.first() {
                if first.is_ascii_lowercase() {
                    let bucket = (first - b'a') as usize;
                    let mut cnt = 0usize;
                    for id in start..end {
                        let w = inner.word_at(id)?;
                        if char_len(w) >= 3 {
                            cnt += 1;
                        }
                    }
                    prefix1_counts[bucket] += cnt;
                }
            }
        }
        inner.prefix1_counts = prefix1_counts;
        Ok(inner)
    }

    #[inline]
    fn word_at(&self, id: usize) -> PyResult<&str> {
        if id >= self.word_count {
            return Err(PyValueError::new_err("corrupt word index: word id out of range"));
        }
        let off_pos = self.word_offsets_off + id * 4;
        let start = read_u32(&self.mmap, off_pos)? as usize;
        let end = read_u32(&self.mmap, off_pos + 4)? as usize;
        if start > end || end > self.words_blob_len {
            return Err(PyValueError::new_err(
                "corrupt word index: word slice out of bounds",
            ));
        }
        let slice = &self.mmap[self.words_blob_off + start..self.words_blob_off + end];
        std::str::from_utf8(slice)
            .map_err(|_| PyValueError::new_err("corrupt word index: invalid UTF-8 word"))
    }

    #[inline]
    fn p2_entry(&self, idx: usize) -> PyResult<(&[u8], usize, usize)> {
        if idx >= self.p2_count {
            return Err(PyValueError::new_err("corrupt word index: p2 index out of range"));
        }
        let base = self.p2_table_off + idx * P2_REC_SIZE;
        let len = self.mmap[base + 8] as usize;
        if len == 0 || len > 8 {
            return Err(PyValueError::new_err("corrupt word index: invalid p2 prefix length"));
        }
        let start = read_u32(&self.mmap, base + 12)? as usize;
        let end = read_u32(&self.mmap, base + 16)? as usize;
        Ok((&self.mmap[base..base + len], start, end))
    }

    fn binary_search_range(&self, mut lo: usize, mut hi: usize, target: &[u8]) -> PyResult<Option<usize>> {
        while lo < hi {
            let mid = lo + (hi - lo) / 2;
            let w = self.word_at(mid)?.as_bytes();
            match w.cmp(target) {
                Ordering::Less => lo = mid + 1,
                Ordering::Greater => hi = mid,
                Ordering::Equal => return Ok(Some(mid)),
            }
        }
        Ok(None)
    }

    fn lower_bound_range(&self, mut lo: usize, mut hi: usize, target: &[u8]) -> PyResult<usize> {
        while lo < hi {
            let mid = lo + (hi - lo) / 2;
            let w = self.word_at(mid)?.as_bytes();
            if w < target {
                lo = mid + 1;
            } else {
                hi = mid;
            }
        }
        Ok(lo)
    }

    fn find_p2(&self, target: &[u8]) -> PyResult<Option<(usize, usize)>> {
        let mut lo = 0usize;
        let mut hi = self.p2_count;
        while lo < hi {
            let mid = lo + (hi - lo) / 2;
            let (p2, start, end) = self.p2_entry(mid)?;
            match p2.cmp(target) {
                Ordering::Less => lo = mid + 1,
                Ordering::Greater => hi = mid,
                Ordering::Equal => return Ok(Some((start, end))),
            }
        }
        Ok(None)
    }

    fn find_p2_lower_bound(&self, target: &[u8]) -> PyResult<usize> {
        let mut lo = 0usize;
        let mut hi = self.p2_count;
        while lo < hi {
            let mid = lo + (hi - lo) / 2;
            let (p2, _, _) = self.p2_entry(mid)?;
            if p2 < target {
                lo = mid + 1;
            } else {
                hi = mid;
            }
        }
        Ok(lo)
    }

    fn contains_normalized(&self, w: &str) -> PyResult<bool> {
        if w.is_empty() || w.contains('\n') || w.contains('\r') {
            return Ok(false);
        }
        if char_len(w) < 2 {
            Ok(self.binary_search_range(0, self.short_count, w.as_bytes())?.is_some())
        } else {
            Ok(self
                .binary_search_range(self.short_count, self.word_count, w.as_bytes())?
                .is_some())
        }
    }

    /// Invoke `cb` for every word matching `prefix` with `char_len(w) >= min_len`.
    /// Stops early if `cb` returns `Ok(false)`.
    fn visit_prefix<F>(&self, prefix: &str, min_len: usize, mut cb: F) -> PyResult<()>
    where
        F: FnMut(&str) -> PyResult<bool>,
    {
        let p = normalize_word(prefix);
        if p.is_empty() {
            return Ok(());
        }
        let plen = char_len(&p);
        if plen == 1 {
            if min_len <= 1 && self.binary_search_range(0, self.short_count, p.as_bytes())?.is_some()
            {
                if !cb(&p)? {
                    return Ok(());
                }
            }
            let p_bytes = p.as_bytes();
            let mut idx = self.find_p2_lower_bound(p_bytes)?;
            while idx < self.p2_count {
                let (p2, start, end) = self.p2_entry(idx)?;
                if !p2.starts_with(p_bytes) {
                    break;
                }
                for id in start..end {
                    let w = self.word_at(id)?;
                    if char_len(w) >= min_len && !cb(w)? {
                        return Ok(());
                    }
                }
                idx += 1;
            }
            return Ok(());
        }

        let p2 = prefix2_bytes(&p);
        let Some((start, end)) = self.find_p2(p2)? else {
            return Ok(());
        };
        let p_bytes = p.as_bytes();
        let lo = if p_bytes.len() == p2.len() {
            start
        } else {
            self.lower_bound_range(start, end, p_bytes)?
        };
        for id in lo..end {
            let w = self.word_at(id)?;
            if !w.as_bytes().starts_with(p_bytes) {
                break;
            }
            if char_len(w) >= min_len && !cb(w)? {
                return Ok(());
            }
        }
        Ok(())
    }

    fn has_precomputed_bomb(&self, max_per_frag: usize, min_word_len: usize) -> bool {
        (self.flags & FLAG_HAS_NON_ASCII_ALPHA) == 0
            && max_per_frag == self.bomb_max_per_frag
            && min_word_len == self.bomb_min_word_len
    }

    fn bomb_len(&self, is_three: bool) -> usize {
        if is_three {
            self.bomb3_count
        } else {
            self.bomb2_count
        }
    }

    fn bomb_entry(&self, is_three: bool, idx: usize) -> PyResult<(&[u8], usize, usize)> {
        let (off, count, key_len) = if is_three {
            (self.bomb3_table_off, self.bomb3_count, 3)
        } else {
            (self.bomb2_table_off, self.bomb2_count, 2)
        };
        if idx >= count {
            return Err(PyValueError::new_err("corrupt word index: bomb index out of range"));
        }
        let base = off + idx * BOMB_REC_SIZE;
        let start = read_u32(&self.mmap, base + 4)? as usize;
        let len = read_u32(&self.mmap, base + 8)? as usize;
        let end = start
            .checked_add(len)
            .ok_or_else(|| PyValueError::new_err("corrupt word index: bomb slice overflow"))?;
        if end > self.bomb_ids_count {
            return Err(PyValueError::new_err(
                "corrupt word index: bomb slice out of bounds",
            ));
        }
        Ok((&self.mmap[base..base + key_len], start, len))
    }

    fn find_bomb(&self, is_three: bool, frag: &[u8]) -> PyResult<Option<(usize, usize)>> {
        let key_len = if is_three { 3 } else { 2 };
        if frag.len() != key_len {
            return Ok(None);
        }
        let mut lo = 0usize;
        let mut hi = self.bomb_len(is_three);
        while lo < hi {
            let mid = lo + (hi - lo) / 2;
            let (k, start, len) = self.bomb_entry(is_three, mid)?;
            match k.cmp(frag) {
                Ordering::Less => lo = mid + 1,
                Ordering::Greater => hi = mid,
                Ordering::Equal => return Ok(Some((start, len))),
            }
        }
        Ok(None)
    }

    fn decode_bomb_words_py<'py>(
        &self,
        py: Python<'py>,
        start: usize,
        len: usize,
    ) -> PyResult<Bound<'py, PyList>> {
        let mut items = Vec::with_capacity(len);
        for i in 0..len {
            let word_id = read_u32(&self.mmap, self.bomb_ids_off + (start + i) * 4)? as usize;
            items.push(PyString::new(py, self.word_at(word_id)?));
        }
        PyList::new(py, items)
    }

    fn compute_dynamic_bomb_buckets(
        &self,
        max_per_frag: usize,
        min_word_len: usize,
    ) -> PyResult<(HashMap<String, Vec<String>>, HashMap<String, Vec<String>>)> {
        let mut two: HashMap<String, Vec<String>> = HashMap::new();
        let mut three: HashMap<String, Vec<String>> = HashMap::new();
        let mut chars: Vec<char> = Vec::with_capacity(64);
        let mut seen_two: HashSet<String> = HashSet::new();
        let mut seen_three: HashSet<String> = HashSet::new();

        for id in 0..self.word_count {
            let w = self.word_at(id)?;
            if char_len(w) < min_word_len || !is_py_alpha(w) {
                continue;
            }
            chars.clear();
            chars.extend(w.chars());
            seen_two.clear();
            seen_three.clear();

            if chars.len() >= 2 {
                for i in 0..(chars.len() - 1) {
                    let sub: String = chars[i..i + 2].iter().collect();
                    if seen_two.insert(sub.clone()) {
                        let bucket = two.entry(sub).or_default();
                        if bucket.len() < max_per_frag {
                            bucket.push(w.to_owned());
                        }
                    }
                }
            }
            if chars.len() >= 3 {
                for i in 0..(chars.len() - 2) {
                    let sub: String = chars[i..i + 3].iter().collect();
                    if seen_three.insert(sub.clone()) {
                        let bucket = three.entry(sub).or_default();
                        if bucket.len() < max_per_frag {
                            bucket.push(w.to_owned());
                        }
                    }
                }
            }
        }
        Ok((two, three))
    }
}

#[pyclass(frozen, module = "neixo_fast")]
pub struct MmapWordIndex {
    inner: Arc<IndexInner>,
}

#[pymethods]
impl MmapWordIndex {
    #[new]
    fn new(py: Python<'_>, idx_path: &str) -> PyResult<Self> {
        let path = idx_path.to_owned();
        let inner = py.detach(move || IndexInner::open(&path))?;
        Ok(Self {
            inner: Arc::new(inner),
        })
    }

    #[getter]
    fn path(&self) -> &str {
        &self.inner.path
    }

    fn __len__(&self) -> usize {
        self.inner.word_count
    }

    fn __bool__(&self) -> bool {
        self.inner.word_count > 0
    }

    fn contains(&self, word: &Bound<'_, PyAny>) -> PyResult<bool> {
        let Ok(py_str) = word.cast::<PyString>() else {
            return Ok(false);
        };
        let s = py_str.to_str()?;
        let norm = normalize_word(s);
        self.inner.contains_normalized(&norm)
    }

    fn __contains__(&self, word: &Bound<'_, PyAny>) -> PyResult<bool> {
        self.contains(word)
    }

    fn __iter__(&self) -> MmapWordIter {
        MmapWordIter {
            inner: Arc::clone(&self.inner),
            state: Mutex::new(0),
        }
    }

    #[pyo3(signature = (prefix, *, min_len = 3))]
    fn prefix_count(&self, prefix: &str, min_len: i64) -> PyResult<usize> {
        let p = normalize_word(prefix);
        if p.is_empty() {
            return Ok(0);
        }
        let ml = min_len.max(0) as usize;
        if ml == 3 && p.len() == 1 {
            let b = p.as_bytes()[0];
            if b.is_ascii_lowercase() {
                return Ok(self.inner.prefix1_counts[(b - b'a') as usize]);
            }
        }
        let mut count = 0usize;
        self.inner.visit_prefix(&p, ml, |_| {
            count += 1;
            Ok(true)
        })?;
        Ok(count)
    }

    #[pyo3(signature = (prefix, *, min_len = 3, exclude = None, limit = None))]
    fn count_prefix_available(
        &self,
        prefix: &str,
        min_len: i64,
        exclude: Option<&Bound<'_, PyAny>>,
        limit: Option<i64>,
    ) -> PyResult<usize> {
        if let Some(lim) = limit {
            if lim <= 0 {
                return Ok(0);
            }
        }
        let ml = min_len.max(0) as usize;
        let lim = limit.map(|l| l as usize);

        let fast_exclude: Option<HashSet<String>> = match exclude {
            None => Some(HashSet::new()),
            Some(obj) if obj.is_instance_of::<PySet>() || obj.is_instance_of::<PyFrozenSet>() => {
                let len = obj.len()?;
                if len == 0 {
                    Some(HashSet::new())
                } else if len <= 10_000 {
                    let mut set = HashSet::with_capacity(len);
                    let mut all_str = true;
                    for item in obj.try_iter()? {
                        let item = item?;
                        if let Ok(s) = item.extract::<String>() {
                            set.insert(s);
                        } else {
                            all_str = false;
                            break;
                        }
                    }
                    if all_str {
                        Some(set)
                    } else {
                        None
                    }
                } else {
                    None
                }
            }
            Some(_) => None,
        };

        let mut avail = 0usize;
        if let Some(excl_set) = fast_exclude {
            self.inner.visit_prefix(prefix, ml, |w| {
                if !excl_set.contains(w) {
                    avail += 1;
                    if let Some(l) = lim {
                        if avail >= l {
                            return Ok(false);
                        }
                    }
                }
                Ok(true)
            })?;
        } else {
            let excl_obj = exclude.expect("checked Some");
            self.inner.visit_prefix(prefix, ml, |w| {
                if !excl_obj.contains(w)? {
                    avail += 1;
                    if let Some(l) = lim {
                        if avail >= l {
                            return Ok(false);
                        }
                    }
                }
                Ok(true)
            })?;
        }
        Ok(avail)
    }

    #[pyo3(signature = (prefix, *, min_len = 3, limit = None))]
    fn words_with_prefix(
        &self,
        prefix: &str,
        min_len: i64,
        limit: Option<i64>,
    ) -> PyResult<Vec<String>> {
        if let Some(lim) = limit {
            if lim <= 0 {
                return Ok(Vec::new());
            }
        }
        let ml = min_len.max(0) as usize;
        let lim = limit.map(|l| l as usize);
        let mut out = Vec::new();
        self.inner.visit_prefix(prefix, ml, |w| {
            out.push(w.to_owned());
            if let Some(l) = lim {
                if out.len() >= l {
                    return Ok(false);
                }
            }
            Ok(true)
        })?;
        Ok(out)
    }

    #[pyo3(signature = (*, min_words = 50, min_len = 3, uppercase = false))]
    fn viable_single_prefixes(
        &self,
        min_words: i64,
        min_len: i64,
        uppercase: bool,
    ) -> PyResult<Vec<String>> {
        let ml = min_len.max(0) as usize;
        let mut out = Vec::new();
        for b in b'a'..=b'z' {
            let cnt = if ml == 3 {
                self.inner.prefix1_counts[(b - b'a') as usize]
            } else {
                let mut c = 0usize;
                let ch = [b];
                let s = std::str::from_utf8(&ch).expect("ascii");
                self.inner.visit_prefix(s, ml, |_| {
                    c += 1;
                    Ok(true)
                })?;
                c
            };
            if (cnt as i64) >= min_words {
                let ch = if uppercase { b.to_ascii_uppercase() } else { b };
                out.push((ch as char).to_string());
            }
        }
        Ok(out)
    }

    #[pyo3(signature = (*, max_per_frag = 60, min_word_len = 3))]
    fn get_bomb_buckets<'py>(
        &self,
        py: Python<'py>,
        max_per_frag: i64,
        min_word_len: i64,
    ) -> PyResult<Bound<'py, PyDict>> {
        let max_per = max_per_frag.max(0) as usize;
        let min_len = min_word_len.max(0) as usize;
        let dict = PyDict::new(py);

        if self.inner.has_precomputed_bomb(max_per, min_len) {
            dict.set_item(
                "two",
                BombBucketMap {
                    inner: Arc::clone(&self.inner),
                    is_three: false,
                },
            )?;
            dict.set_item(
                "three",
                BombBucketMap {
                    inner: Arc::clone(&self.inner),
                    is_three: true,
                },
            )?;
            return Ok(dict);
        }

        let inner = Arc::clone(&self.inner);
        let (two, three) = py.detach(move || inner.compute_dynamic_bomb_buckets(max_per, min_len))?;
        dict.set_item("two", two)?;
        dict.set_item("three", three)?;
        Ok(dict)
    }
}

#[pyclass(frozen, module = "neixo_fast")]
pub struct MmapWordIter {
    inner: Arc<IndexInner>,
    state: Mutex<usize>,
}

#[pymethods]
impl MmapWordIter {
    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__(&self) -> PyResult<Option<String>> {
        let mut idx = self.state.lock().expect("iter lock poisoned");
        if *idx >= self.inner.word_count {
            return Ok(None);
        }
        let w = self.inner.word_at(*idx)?.to_owned();
        *idx += 1;
        Ok(Some(w))
    }
}

/// Zero-copy lazy mapping backed by precomputed Word Bomb u32 tables in `.idx`.
#[pyclass(frozen, module = "neixo_fast")]
pub struct BombBucketMap {
    inner: Arc<IndexInner>,
    is_three: bool,
}

#[pymethods]
impl BombBucketMap {
    fn __len__(&self) -> usize {
        self.inner.bomb_len(self.is_three)
    }

    fn __bool__(&self) -> bool {
        self.inner.bomb_len(self.is_three) > 0
    }

    fn __contains__(&self, key: &Bound<'_, PyAny>) -> PyResult<bool> {
        let Ok(py_str) = key.cast::<PyString>() else {
            return Ok(false);
        };
        let s = py_str.to_str()?;
        Ok(self.inner.find_bomb(self.is_three, s.as_bytes())?.is_some())
    }

    fn __getitem__<'py>(
        &self,
        py: Python<'py>,
        key: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        let Ok(py_str) = key.cast::<PyString>() else {
            return Err(PyKeyError::new_err(key.clone().unbind()));
        };
        let s = py_str.to_str()?;
        match self.inner.find_bomb(self.is_three, s.as_bytes())? {
            Some((start, len)) => self.inner.decode_bomb_words_py(py, start, len),
            None => Err(PyKeyError::new_err(s.to_owned())),
        }
    }

    #[pyo3(signature = (key, default = None))]
    fn get<'py>(
        &self,
        py: Python<'py>,
        key: &Bound<'py, PyAny>,
        default: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Py<PyAny>> {
        let fallback = || match default {
            Some(d) => d.clone().unbind(),
            None => py.None(),
        };
        let Ok(py_str) = key.cast::<PyString>() else {
            return Ok(fallback());
        };
        let s = py_str.to_str()?;
        match self.inner.find_bomb(self.is_three, s.as_bytes())? {
            Some((start, len)) => {
                let words = self.inner.decode_bomb_words_py(py, start, len)?;
                Ok(words.into_any().unbind())
            }
            None => Ok(fallback()),
        }
    }

    fn __iter__(&self) -> BombBucketIter {
        BombBucketIter {
            inner: Arc::clone(&self.inner),
            is_three: self.is_three,
            mode: 0,
            state: Mutex::new(0),
        }
    }

    fn keys(&self) -> BombBucketView {
        BombBucketView {
            inner: Arc::clone(&self.inner),
            is_three: self.is_three,
            mode: 0,
        }
    }

    fn values(&self) -> BombBucketView {
        BombBucketView {
            inner: Arc::clone(&self.inner),
            is_three: self.is_three,
            mode: 1,
        }
    }

    fn items(&self) -> BombBucketView {
        BombBucketView {
            inner: Arc::clone(&self.inner),
            is_three: self.is_three,
            mode: 2,
        }
    }

    fn __repr__(&self) -> String {
        let kind = if self.is_three { "three" } else { "two" };
        format!("<BombBucketMap({kind}, {} frags)>", self.inner.bomb_len(self.is_three))
    }
}

#[pyclass(frozen, module = "neixo_fast")]
pub struct BombBucketView {
    inner: Arc<IndexInner>,
    is_three: bool,
    mode: u8, // 0 = keys, 1 = values, 2 = items
}

#[pymethods]
impl BombBucketView {
    fn __len__(&self) -> usize {
        self.inner.bomb_len(self.is_three)
    }

    fn __iter__(&self) -> BombBucketIter {
        BombBucketIter {
            inner: Arc::clone(&self.inner),
            is_three: self.is_three,
            mode: self.mode,
            state: Mutex::new(0),
        }
    }

    fn __contains__(&self, item: &Bound<'_, PyAny>) -> PyResult<bool> {
        if self.mode != 0 {
            return Ok(false);
        }
        let Ok(py_str) = item.cast::<PyString>() else {
            return Ok(false);
        };
        Ok(self
            .inner
            .find_bomb(self.is_three, py_str.to_str()?.as_bytes())?
            .is_some())
    }
}

#[pyclass(frozen, module = "neixo_fast")]
pub struct BombBucketIter {
    inner: Arc<IndexInner>,
    is_three: bool,
    mode: u8,
    state: Mutex<usize>,
}

#[pymethods]
impl BombBucketIter {
    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__(&self, py: Python<'_>) -> PyResult<Option<Py<PyAny>>> {
        let mut idx = self.state.lock().expect("bomb iter lock poisoned");
        let count = self.inner.bomb_len(self.is_three);
        if *idx >= count {
            return Ok(None);
        }
        let (key_bytes, start, len) = self.inner.bomb_entry(self.is_three, *idx)?;
        *idx += 1;
        match self.mode {
            0 => {
                let k = std::str::from_utf8(key_bytes)
                    .map_err(|_| PyValueError::new_err("corrupt bomb key"))?;
                Ok(Some(PyString::new(py, k).into_any().unbind()))
            }
            1 => {
                let words = self.inner.decode_bomb_words_py(py, start, len)?;
                Ok(Some(words.into_any().unbind()))
            }
            _ => {
                let k = std::str::from_utf8(key_bytes)
                    .map_err(|_| PyValueError::new_err("corrupt bomb key"))?;
                let words = self.inner.decode_bomb_words_py(py, start, len)?;
                let tup = PyTuple::new(
                    py,
                    [PyString::new(py, k).into_any(), words.into_any()],
                )?;
                Ok(Some(tup.into_any().unbind()))
            }
        }
    }
}
