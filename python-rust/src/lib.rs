//! Optional whole-document codec. Only ordinary Python objects escape a call.
//! Python keeps the filters, mutation checks, subclasses and error diagnostics.

#![forbid(unsafe_code)]

mod generated;

use generated::Codec;
use panir::{MetaFields, Pandoc, Text};
use pyo3::exceptions::{PyAttributeError, PyException, PyOverflowError, PyUnicodeEncodeError};
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};
use pyo3::{IntoPyObjectExt, intern, prelude::*};

type Obj<'p> = Bound<'p, PyAny>;

// A private decline signal. The Python codec handles nonstandard values and
// supplies its own diagnostics. Never catch arbitrary exceptions from Python.
pyo3::create_exception!(_panir_rust, Unsupported, PyException);

fn unsupported() -> PyErr {
    Unsupported::new_err(())
}

fn fast_path<T>(py: Python<'_>, result: PyResult<T>) -> PyResult<Option<T>> {
    match result {
        Ok(value) => Ok(Some(value)),
        Err(e)
            if e.is_instance_of::<Unsupported>(py)
                || e.is_instance_of::<PyOverflowError>(py)
                || e.is_instance_of::<PyUnicodeEncodeError>(py)
                || e.is_instance_of::<PyAttributeError>(py) =>
        {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

#[pymethods]
impl Codec {
    #[new]
    fn new(types: &Obj<'_>, node_dict: Py<PyAny>) -> PyResult<Self> {
        Self::bind_types(types, node_dict)
    }

    fn loads<'p>(&self, py: Python<'p>, data: &Bound<'p, PyBytes>) -> PyResult<Option<Obj<'p>>> {
        let bytes = data.as_bytes();
        let Ok(doc) = py.detach(|| panir::from_slice(bytes)) else {
            return Ok(None);
        };
        let cx = Context::new(self, py);
        fast_path(py, doc.to_py(cx, self.Pandoc.class.bind(py)))
    }

    fn dumps(&self, py: Python<'_>, doc: &Obj<'_>) -> PyResult<Option<String>> {
        let result = Pandoc::from_py(Context::new(self, py), doc);
        Ok(fast_path(py, result)?.map(|ast| py.detach(|| panir::to_string(&ast))))
    }
}

#[pymodule]
fn _panir_rust(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("version", env!("CARGO_PKG_VERSION"))?;
    m.add("schema_id", generated::SCHEMA_ID)?;
    m.add_class::<Codec>()
}

// Cache each interpreter's actual classes and slot setters, as in _fast.py.
// Only a checked Rust value can be used to bypass Python's field coercions.
struct Constructor<const N: usize> {
    class: Py<PyAny>,
    setters: [Py<PyAny>; N],
    specs: [Py<PyAny>; N],
}

impl<const N: usize> Constructor<N> {
    fn new(class: Obj<'_>) -> PyResult<Self> {
        Ok(Self {
            setters: class.getattr("_setters")?.extract()?,
            specs: class.getattr("_spec_list")?.extract()?,
            class: class.unbind(),
        })
    }

    fn make<'p>(&self, cx: Context<'_, 'p>, fields: [Obj<'p>; N]) -> PyResult<Obj<'p>> {
        let node = cx.codec.new_object.bind(cx.py).call1((&self.class,))?;
        for (setter, value) in self.setters.iter().zip(fields) {
            setter.bind(cx.py).call1((&node, value))?;
        }
        Ok(node)
    }
}

#[derive(Clone, Copy)]
struct Context<'a, 'p> {
    codec: &'a Codec,
    py: Python<'p>,
    depth: usize,
    stack: usize,
}

fn stack_position() -> usize {
    let here = 0u8;
    std::hint::black_box(&here) as *const u8 as usize
}

impl<'a, 'p> Context<'a, 'p> {
    fn new(codec: &'a Codec, py: Python<'p>) -> Self {
        Self {
            codec,
            py,
            depth: 0,
            stack: stack_position(),
        }
    }

    // This walk has its own stack costs (particularly in debug builds).
    // Bound it in both directions, including on cyclic Python inputs.
    fn descend(mut self) -> PyResult<Self> {
        if self.depth >= panir::MAX_DEPTH || self.stack.abs_diff(stack_position()) > 384 * 1024 {
            return Err(unsupported());
        }
        self.depth += 1;
        Ok(self)
    }
}

// A document's version is no field of pandoc's (Python: a property).
fn version_to_py<'p>(doc: &Pandoc, obj: Obj<'p>) -> PyResult<Obj<'p>> {
    let version = PyTuple::new(obj.py(), doc.api_version())?;
    obj.setattr(intern!(obj.py(), "api_version"), version)?;
    Ok(obj)
}

fn version_from_py(doc: &mut Pandoc, obj: &Obj<'_>) -> PyResult<()> {
    let version: Vec<i64> = obj.getattr(intern!(obj.py(), "api_version"))?.extract()?;
    doc.set_api_version(&version).map_err(|_| unsupported())
}

trait Bridge: Sized {
    fn to_py<'p>(&self, cx: Context<'_, 'p>, spec: &Obj<'p>) -> PyResult<Obj<'p>>;
    fn from_py(cx: Context<'_, '_>, obj: &Obj<'_>) -> PyResult<Self>;
}

macro_rules! scalar {
    ($rust:ty, $python:ty) => {
        impl Bridge for $rust {
            fn to_py<'p>(&self, cx: Context<'_, 'p>, _: &Obj<'p>) -> PyResult<Obj<'p>> {
                self.into_bound_py_any(cx.py)
            }

            fn from_py(_: Context<'_, '_>, obj: &Obj<'_>) -> PyResult<Self> {
                if !obj.is_exact_instance_of::<$python>() {
                    return Err(unsupported());
                }
                obj.extract()
            }
        }
    };
}

scalar!(bool, PyBool);
scalar!(i64, PyInt);
scalar!(f64, PyFloat);

impl Bridge for Text {
    fn to_py<'p>(&self, cx: Context<'_, 'p>, _: &Obj<'p>) -> PyResult<Obj<'p>> {
        self.as_str().into_bound_py_any(cx.py)
    }

    fn from_py(_: Context<'_, '_>, obj: &Obj<'_>) -> PyResult<Self> {
        if !obj.is_exact_instance_of::<PyString>() {
            return Err(unsupported());
        }
        Ok(obj.extract::<&str>()?.into())
    }
}

impl<T: Bridge> Bridge for Vec<T> {
    fn to_py<'p>(&self, cx: Context<'_, 'p>, spec: &Obj<'p>) -> PyResult<Obj<'p>> {
        let item = spec.getattr(intern!(cx.py, "item"))?;
        let result = spec.getattr(intern!(cx.py, "cls"))?.call1((spec,))?;
        let list = result.cast::<PyList>()?;
        for x in self {
            list.append(x.to_py(cx, &item)?)?;
        }
        Ok(result)
    }

    fn from_py(cx: Context<'_, '_>, obj: &Obj<'_>) -> PyResult<Self> {
        let xs = obj.cast::<PyList>().map_err(|_| unsupported())?;
        xs.iter().map(|x| T::from_py(cx, &x)).collect()
    }
}

impl<T: Bridge> Bridge for Option<T> {
    fn to_py<'p>(&self, cx: Context<'_, 'p>, spec: &Obj<'p>) -> PyResult<Obj<'p>> {
        match self {
            Some(x) => x.to_py(cx, &spec.getattr("item")?),
            None => Ok(cx.py.None().into_bound(cx.py)),
        }
    }

    fn from_py(cx: Context<'_, '_>, obj: &Obj<'_>) -> PyResult<Self> {
        if obj.is_none() {
            Ok(None)
        } else {
            T::from_py(cx, obj).map(Some)
        }
    }
}

impl<A: Bridge, B: Bridge> Bridge for (A, B) {
    fn to_py<'p>(&self, cx: Context<'_, 'p>, spec: &Obj<'p>) -> PyResult<Obj<'p>> {
        let items = spec.getattr("items")?;
        (
            self.0.to_py(cx, &items.get_item(0)?)?,
            self.1.to_py(cx, &items.get_item(1)?)?,
        )
            .into_bound_py_any(cx.py)
    }

    fn from_py(cx: Context<'_, '_>, obj: &Obj<'_>) -> PyResult<Self> {
        let pair = obj.cast_exact::<PyTuple>().map_err(|_| unsupported())?;
        if pair.len() != 2 {
            return Err(unsupported());
        }
        Ok((
            A::from_py(cx, &pair.get_item(0)?)?,
            B::from_py(cx, &pair.get_item(1)?)?,
        ))
    }
}

impl<T: Bridge> Bridge for MetaFields<T> {
    fn to_py<'p>(&self, cx: Context<'_, 'p>, spec: &Obj<'p>) -> PyResult<Obj<'p>> {
        let item = spec.getattr("value")?;
        let result = cx.codec.node_dict.bind(cx.py).call1((spec,))?;
        let dict = result.cast::<PyDict>()?;
        for (key, value) in self.iter() {
            dict.set_item(key.as_str(), value.to_py(cx, &item)?)?;
        }
        Ok(result)
    }

    fn from_py(cx: Context<'_, '_>, obj: &Obj<'_>) -> PyResult<Self> {
        let dict = obj.cast::<PyDict>().map_err(|_| unsupported())?;
        let mut result = Self::new();
        for pair in dict.items().iter() {
            let key = Text::from_py(cx, &pair.get_item(0)?)?;
            result.insert(key, T::from_py(cx, &pair.get_item(1)?)?);
        }
        Ok(result)
    }
}
