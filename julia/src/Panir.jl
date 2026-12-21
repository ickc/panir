"""
pandoc's document AST, generated from pandoc-types: types, pandoc's JSON,
walking and filters.

```julia
using Panir
doc = Panir.parse(json)                 # checked
upper(s::Str, ctx) = Str(uppercase(s.text))    # a method per node type
walk!(upper, doc)
Panir.serialize(doc)
```
"""
module Panir

import JSON
# metadata keeps its fields in the order they were added, as pandoc-types 1.24's
# MetaFields
using OrderedCollections: OrderedDict
using PrecompileTools: @setup_workload, @compile_workload

"Any node of pandoc's AST: a constructor (`Str`, `Para`, ...) or a product (`Attr`, ...)."
abstract type Node end

# A node's inner constructor takes this, then its fields as they are (from
# JSON, or a constructor that made them its own).
struct _Fields end
const _FIELDS = _Fields()

include("generated.jl")
include("core.jl")
include("onepass.jl")
include("walk.jl")
include("meta.jl")
include("options.jl")

include("precompile.jl")

export Node, ASTDecodeError, ASTTypeError, ASTDepthError, Context, Conversion, walk!, skip_children!, check_unique, run_filter, stringify, inlines, blocks, truthy, lookup, items,
    inlines_of, blocks_of, to_roman_numeral, lua_number, Options, to_data, yaml_block, yaml_filter, OrderedDict

# Panir's API too, reached as `Panir.X`: names Julia or other packages have.
# (`public` is Julia 1.11's; 1.10 can't read it)
VERSION >= v"1.11" && eval(Expr(:public, :parse, :serialize, :fromjson, :tojson, :sibling, :MAX_DEPTH,
                                :text, :boolean, :number, :list, :dict, :handoff, :hand_over, _PUBLIC...))

end
