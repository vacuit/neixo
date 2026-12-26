mod img;
mod word_index;

use pyo3::prelude::*;

#[pymodule]
fn neixo_fast(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(word_index::build_word_index_file, m)?)?;
    m.add_function(wrap_pyfunction!(img::create_metallic_gradient, m)?)?;
    m.add_function(wrap_pyfunction!(img::build_diagonal_gradient, m)?)?;
    m.add_class::<word_index::MmapWordIndex>()?;
    m.add_class::<word_index::MmapWordIter>()?;
    m.add_class::<word_index::BombBucketMap>()?;
    m.add_class::<word_index::BombBucketView>()?;
    m.add_class::<word_index::BombBucketIter>()?;
    Ok(())
}
