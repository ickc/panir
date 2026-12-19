//! [`MetaFields`]: the map of [`Meta`](crate::Meta) and
//! [`MetaValue::MetaMap`](crate::MetaValue::MetaMap), as pandoc-types 1.24's.

use std::hash::{Hash, Hasher};
use std::ops::{Deref, DerefMut};

use indexmap::IndexMap;

use crate::Text;

/// A map from text to values that keeps its fields in the order they were
/// added, as pandoc's (pandoc-types 1.24's `MetaFields`): read in the JSON's
/// order and written in its own. Inserting a key that is there already
/// replaces the value where it is, as pandoc's `setMeta` does.
///
/// It is an [`IndexMap`] (`Deref` to one: `get`, `insert`, `iter`,
/// ...) whose `==` and hash take the order into account, as two metadata
/// maps that differ only in order are different documents to pandoc, and
/// whose `remove` keeps the other fields' order.
///
/// ```
/// let mut meta = panir::Meta::new();
/// meta.insert("title".into(), "T".into());
/// meta.insert("author".into(), "A".into());
/// meta.insert("title".into(), "U".into());
/// assert_eq!(meta.keys().map(|k| k.as_str()).collect::<Vec<_>>(), ["title", "author"]);
/// ```
#[derive(Clone, Debug)]
pub struct MetaFields<V>(pub IndexMap<Text, V>);

impl<V> MetaFields<V> {
    /// An empty map.
    pub fn new() -> Self {
        MetaFields(IndexMap::new())
    }
}

impl<V> MetaFields<V> {
    /// Remove a field, keeping the others' order, as pandoc's `deleteMeta`
    /// (`IndexMap`'s `shift_remove`; its `remove` would move the last field
    /// into the removed one's place).
    pub fn remove<Q>(&mut self, key: &Q) -> Option<V>
    where
        Q: ?Sized + Hash + indexmap::Equivalent<Text>,
    {
        self.0.shift_remove(key)
    }
}

impl<V> Default for MetaFields<V> {
    fn default() -> Self {
        MetaFields::new()
    }
}

impl<V> Deref for MetaFields<V> {
    type Target = IndexMap<Text, V>;
    fn deref(&self) -> &Self::Target {
        &self.0
    }
}

impl<V> DerefMut for MetaFields<V> {
    fn deref_mut(&mut self) -> &mut Self::Target {
        &mut self.0
    }
}

impl<V: PartialEq> PartialEq for MetaFields<V> {
    fn eq(&self, other: &Self) -> bool {
        self.len() == other.len() && self.iter().eq(other.iter())
    }
}

impl<V: Eq> Eq for MetaFields<V> {}

impl<V: Hash> Hash for MetaFields<V> {
    fn hash<H: Hasher>(&self, h: &mut H) {
        self.len().hash(h);
        for (k, v) in self.iter() {
            k.hash(h);
            v.hash(h);
        }
    }
}

impl<V> From<IndexMap<Text, V>> for MetaFields<V> {
    fn from(m: IndexMap<Text, V>) -> Self {
        MetaFields(m)
    }
}

impl<V, const N: usize> From<[(Text, V); N]> for MetaFields<V> {
    fn from(fields: [(Text, V); N]) -> Self {
        fields.into_iter().collect()
    }
}

impl<V> FromIterator<(Text, V)> for MetaFields<V> {
    fn from_iter<I: IntoIterator<Item = (Text, V)>>(iter: I) -> Self {
        MetaFields(iter.into_iter().collect())
    }
}

impl<V> Extend<(Text, V)> for MetaFields<V> {
    fn extend<I: IntoIterator<Item = (Text, V)>>(&mut self, iter: I) {
        self.0.extend(iter)
    }
}

impl<V> IntoIterator for MetaFields<V> {
    type Item = (Text, V);
    type IntoIter = indexmap::map::IntoIter<Text, V>;
    fn into_iter(self) -> Self::IntoIter {
        self.0.into_iter()
    }
}

impl<'a, V> IntoIterator for &'a MetaFields<V> {
    type Item = (&'a Text, &'a V);
    type IntoIter = indexmap::map::Iter<'a, Text, V>;
    fn into_iter(self) -> Self::IntoIter {
        self.0.iter()
    }
}

impl<'a, V> IntoIterator for &'a mut MetaFields<V> {
    type Item = (&'a Text, &'a mut V);
    type IntoIter = indexmap::map::IterMut<'a, Text, V>;
    fn into_iter(self) -> Self::IntoIter {
        self.0.iter_mut()
    }
}

impl<V: serde::Serialize> serde::Serialize for MetaFields<V> {
    fn serialize<S: serde::Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        self.0.serialize(s)
    }
}

impl<'de, V: serde::Deserialize<'de>> serde::Deserialize<'de> for MetaFields<V> {
    fn deserialize<D: serde::Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        IndexMap::deserialize(d).map(MetaFields)
    }
}
