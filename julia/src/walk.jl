# Walking a document, and filters as functions with a method per node type.

"""
    Conversion(; format, input_format, output_format, reader_options, writer_options, options, sandbox)
    Conversion(args, env)
    Conversion(context; options = nothing)

The pandoc conversion a filter runs in, as panir's Python `Conversion`: the
output format's name (`format`, what pandoc passes a JSON filter), and,
when known, the input and output formats with extensions, the reader's
options, the writer's (Lua's `PANDOC_WRITER_OPTIONS`, keyed as pandoc's
JSON keys the reader's: Lua's `number_sections` is `"number-sections"`,
with Lua's values, `"top-level-chapter"`) and the conversion's options
(defaults-file keys). A filter method finds it in `ctx.conversion`.

`sandbox` is whether pandoc's sandbox is on for the conversion (however it
was set: `--sandbox`, the options, a defaults file), as libpandoc (1.13
and later) tells the filters it runs: `true`, `false`, or `nothing` where
nothing said (plain pandoc tells its filters nothing of it). A host reading
fragments through the conversion (LibPandoc.jl's `read(text,
ctx.conversion)`) reads them in pandoc's sandbox when it is on, or when
`nothing`: what can't be told counts as sandboxed.

`Conversion(args, env)` reads it as a JSON filter under pandoc gets it:
the output format as the first argument, `\$PANDOC_READER_OPTIONS`; and
where set, as libpandoc sets them, `\$PANDOC_INPUT_FORMAT` and
`\$PANDOC_OUTPUT_FORMAT` (proposed to pandoc in jgm/pandoc#11016),
`\$PANDOC_WRITER_OPTIONS` (from libpandoc 1.10) and `\$PANDOC_SANDBOX`
(`"true"` or `"false"`, from 1.13; anything else is `nothing`).

`Conversion(context; options)` is the conversion libpandoc describes to a
filter it calls in process: its context (parsed), `"format"`,
`"input-format"`, `"output-format"`, `"reader-options"`,
`"writer-options"` (from libpandoc 1.10) and `"sandbox"` (1.13); and, if
the host knows them, the conversion's `options` (defaults-file keys),
which the context doesn't carry. What the context lacks is `nothing`.
"""
Base.@kwdef struct Conversion
    format::Union{Nothing, String} = nothing
    input_format::Union{Nothing, String} = nothing
    output_format::Union{Nothing, String} = nothing
    reader_options::Union{Nothing, AbstractDict} = nothing
    writer_options::Union{Nothing, AbstractDict} = nothing
    options::Union{Nothing, AbstractDict} = nothing
    sandbox::Union{Nothing, Bool} = nothing
end

function Conversion(args::AbstractVector{<:AbstractString}, env::AbstractDict)
    nonempty(k) = (v = get(env, k, ""); isempty(v) ? nothing : String(v))
    json(k) = (v = nonempty(k); v === nothing ? nothing : JSON.parse(v))
    Conversion(; format = isempty(args) ? nothing : String(args[1]),
               input_format = nonempty("PANDOC_INPUT_FORMAT"),
               output_format = nonempty("PANDOC_OUTPUT_FORMAT"),
               reader_options = json("PANDOC_READER_OPTIONS"),
               writer_options = json("PANDOC_WRITER_OPTIONS"),
               sandbox = get(_SANDBOX, get(env, "PANDOC_SANDBOX", ""), nothing))
end

const _SANDBOX = Dict("true" => true, "false" => false)

function Conversion(context::AbstractDict; options::Union{Nothing, AbstractDict} = nothing)
    text(k) = (v = get(context, k, nothing); v isa AbstractString && !isempty(v) ? String(v) : nothing)
    dict(k) = (v = get(context, k, nothing); v isa AbstractDict ? v : nothing)
    sandbox = get(context, "sandbox", nothing)
    Conversion(; format = text("format"), input_format = text("input-format"),
               output_format = text("output-format"), reader_options = dict("reader-options"),
               writer_options = dict("writer-options"), options,
               sandbox = sandbox isa Bool ? sandbox : nothing)
end

_conversion(c::Conversion) = c
_conversion(format::Nothing) = Conversion()
_conversion(format::AbstractString) = Conversion(; format = String(format))

"""
Where a node is, for a filter method that takes it: `parent` (the node whose
field holds it), `field`, `container` (the list it is in, or the map) and
its `index` there (or key), so that `ctx.container[ctx.index]` is the node;
`next` and `prev`, its neighbours in that list (or `nothing`); `path` from
the document (or the fragment), as in errors and in pandoc's JSON, which
count from 0 (`[:blocks, 0, :content, 3]`), and as text, `where`
(`blocks[0].content[3]`); `ancestors`, the nodes above
it, the document first, the parent last; `doc` (`nothing` in a fragment), `conversion` (the pandoc run, a `Conversion`) and `format` (its
output format's name).

A method may change `container` itself (remove the node before this one,
say); it may not take its own node out of it (return an empty vector).
"""
struct Context
    parent::Any
    field::Union{Nothing, Symbol}
    container::Any
    index::Any
    path::Vector{Any}
    doc::Any
    conversion::Conversion
    format::Union{Nothing, String}
    topdown::Bool
    skip::Base.RefValue{Bool}
    ancestors::Vector{Any}
end

# The neighbour of a node in its list, `step` after it, or `nothing`.
function _sibling(ctx::Context, step::Integer)
    container, index = getfield(ctx, :container), getfield(ctx, :index)
    container isa AbstractVector && index isa Integer || return nothing
    i = index + step
    1 <= i <= length(container) ? container[i] : nothing
end

Base.propertynames(::Context) = (fieldnames(Context)..., :next, :prev, :where)
Base.getproperty(ctx::Context, name::Symbol) =
    name === :next ? _sibling(ctx, 1) : name === :prev ? _sibling(ctx, -1) :
    name === :where ? _format_path(getfield(ctx, :path)) : getfield(ctx, name)

"""
    skip_children!(ctx)

Don't walk the node's children, or its replacement's (Lua's `return el,
false`). Only with `traverse = :topdown`: otherwise the children were walked
first.
"""
function skip_children!(ctx::Context)
    ctx.topdown || throw(ArgumentError(
        "skip_children! needs traverse = :topdown (otherwise the children were walked first)"))
    ctx.skip[] = true
    nothing
end

Base.show(io::IO, ctx::Context) =
    print(io, "Context(at ", _format_path(ctx.path), ", parent ", typeof(ctx.parent), ")")

# Where the walk is, a step at a time: a field or an index, after what came
# before. (A vector copied and extended for every node took time by the
# depth of the document: a second for 8,000 nested Emph.)
struct _Path
    before::Union{Nothing, _Path}
    step::Any
end

function _steps(path::Union{Nothing, _Path})
    steps = Any[]
    while path !== nothing
        push!(steps, path.step)
        path = path.before
    end
    reverse!(steps)
end

const _Frame = Tuple{Any, Symbol, Any, Any, Union{Nothing, _Path}}  # parent, field (:_ for none), container, index, path

# Which nodes a walk calls the filter on, and which lists: bits. (As
# closures they were compiled again for every type of node.)
const _INLINES, _BLOCKS, _OTHERS, _DOCUMENT = 0x01, 0x02, 0x04, 0x08
_kind(::Inline) = _INLINES
_kind(::Block) = _BLOCKS
_kind(::Pandoc) = _DOCUMENT
_kind(::Node) = _OTHERS
_kind(::Vector{Inline}) = _INLINES
_kind(::Vector{Block}) = _BLOCKS
_kind(::Any) = 0x00  # (other lists: no function of Lua's is for them)

"""
How deep a walk goes: `MAX_DEPTH` (256) nodes in one another, as Rust's
panir reads and walks. Deeper, `walk!` stops with an `ASTDepthError`: a
document that deep, or a top-down method whose result holds what it
matched (each result walked, without end). A walk a method starts goes on
from where the walk it is in is.
"""
const MAX_DEPTH = 256

"""
A walk nested deeper than `Panir.MAX_DEPTH` (256) nodes: a document that
deep, or a top-down method whose result holds what it matched, walked
without end. `path` is where it stopped, as in `ASTTypeError`.
"""
struct ASTDepthError <: Exception
    path::Vector{Any}
end

Base.showerror(io::IO, e::ASTDepthError) = print(io, _format_path(e.path),
    isempty(e.path) ? "" : ": ", "nested more than $MAX_DEPTH levels deep (a document that deep, ",
    "or a top-down filter's method whose result holds what it matched, walked without end)")

# Not parametric on the filter: the call into it is dynamic anyway (a method
# per node type), and one walker compiled once serves every filter.
mutable struct _Walker
    f::Any
    topdown::Bool
    doc::Any
    conversion::Conversion
    stack::Vector{_Frame}
    base::Int      # the depth of the walk whose method started this one
    wants::UInt8   # which nodes this walk calls `f` on (_INLINES | ...)
    lists::UInt8   # which lists
    arity::Dict{DataType, Int}   # by node type: 2 for f(x, ctx), 1 for f(x), 0 for neither
end

# `f`'s method for `x`: with the context (2), without (1), or none (0);
# found once per type (`applicable` for every node is slow).
_arity(w::_Walker, x) = get!(() -> _method_arity(w.f, typeof(x)), w.arity, typeof(x))

# With both, the method that is more specific for the node (f(s::Str) over
# f(x, ctx)): the most specific method wins, as Julia dispatches. A tie
# goes to the one with the context.
function _method_arity(@nospecialize(f), T::Type)
    with, without = hasmethod(f, Tuple{T, Context}), hasmethod(f, Tuple{T})
    with && without || return with ? 2 : without ? 1 : 0
    a, b = _first(which(f, Tuple{T, Context})), _first(which(f, Tuple{T}))
    b <: a && !(a <: b) ? 1 : 2
end

# The type of a method's first argument: `T`'s bound in f(x::T) where T, the
# element's type in f(xs...), `Union{}` for a method without arguments.
function _first(m::Method)
    ps = Base.unwrap_unionall(m.sig).parameters
    length(ps) >= 2 || return Union{}
    p = Base.rewrap_unionall(Base.unwrapva(ps[2]), m.sig)
    p isa Type ? p : Any
end

# A frame for a node, no deeper than MAX_DEPTH (counting the walks this one
# is in).
@inline function _push!(w::_Walker, frame::_Frame)
    w.base + length(w.stack) >= MAX_DEPTH && throw(ASTDepthError(_steps(frame[5])))
    push!(w.stack, frame)
end

function _context(w::_Walker)
    parent, field, container, index, path = isempty(w.stack) ? (nothing, :_, nothing, nothing, nothing) : w.stack[end]
    Context(parent, field === :_ ? nothing : field, container, index, _steps(path), w.doc, w.conversion,
            w.conversion.format, w.topdown, Ref(false), _ancestors(w.stack))
end

# (a node's frames, one a list it holds, are together)
function _ancestors(stack::Vector{_Frame})
    out = Any[]
    for frame in stack
        p = frame[1]
        p === nothing || !isempty(out) && out[end] === p || push!(out, p)
    end
    out
end

# `f` on `x` (with the context if it has such a method); the result, and
# whether to skip the children
function _call(w::_Walker, x)
    w.wants & _kind(x) == 0x00 && return nothing, false
    n = _arity(w, x)
    n == 0 && return nothing, false
    n == 1 && return w.f(x), false
    ctx = _context(w)
    r = w.f(x, ctx)
    r, ctx.skip[]
end

# Whether `f` has a method for `x` itself, not only one for anything: lists
# and the metadata are values any method would take.
function _specific(@nospecialize(f), x)
    for args in (Tuple{typeof(x), Context}, Tuple{typeof(x)})
        hasmethod(f, args) || continue
        _first(which(f, args)) === Any || return true
    end
    false
end

# `f` on a list or the metadata, if it has a method for it: the result, and
# whether to skip what is in it
function _call_whole(w::_Walker, x)
    _specific(w.f, x) || return nothing, false
    ctx = _context(w)
    r = _arity(w, x) == 2 ? w.f(x, ctx) : w.f(x)
    r, ctx.skip[]
end

# `items`, each node once: one that is there twice is copied where it comes
# again. As in pandoc's Lua filters, whose results are values: the nodes of
# `return {el, el}` are two, changed separately from then on. (One node in
# two places of a document would be changed in both by whatever changes it
# later.)
function _distinct(items::Vector)
    length(items) < 2 && return items
    seen = Base.IdSet{Any}()
    out = items
    for (k, x) in enumerate(items)
        if x in seen
            out === items && (out = copy(items))
            out[k] = deepcopy(x)
        else
            push!(seen, x)
        end
    end
    out
end

# A wrong value `r`, returned by `f`'s method for `x`, where `expected` goes
# (the walk's place).
function _wrong(w::_Walker, x, r, expected::String)
    m = which(w.f, _arity(w, x) == 2 ? Tuple{typeof(x), Context} : Tuple{typeof(x)})
    path = isempty(w.stack) ? Any[] : _steps(w.stack[end][5])
    ASTTypeError(path, expected, _got(r), sprint(show, m))
end

# What a method returned where nodes of type `T` go in a list, as a vector
# of them, converted as pandoc's Lua converts it (as `convert`, in core.jl):
# a string is inlines (its words) or Plain text, an inline a Plain where
# blocks go, one node a list of it; in a vector, a string is a Str or Plain
# text, an inline or a vector of inlines a Plain. `nothing` if it doesn't.
function _as_list(::Type{T}, r) where {T}
    r isa T && return T[r]
    r isa AbstractVector || return _as_lone(T, r)
    out = Vector{T}(undef, length(r))
    for (k, x) in enumerate(r)
        y = _as_item(T, x)
        y === nothing && return nothing
        out[k] = y
    end
    out
end
_as_lone(::Type, r) = nothing
_as_lone(::Type{Inline}, r::AbstractString) = inlines(r)
_as_lone(::Type{Block}, r::Union{AbstractString, Inline}) = Block[convert(Block, r)]
_as_item(::Type{T}, x) where {T} = x isa T ? x : nothing
_as_item(::Type{Inline}, x) = x isa Inline ? x : x isa AbstractString ? Str(String(x)) : nothing
function _as_item(::Type{Block}, x)
    x isa Block && return x
    x isa Union{AbstractString, Inline} && return convert(Block, x)
    x isa AbstractVector || return nothing
    xs = _as_list(Inline, x)
    xs === nothing ? nothing : Plain(_FIELDS, xs)
end

_expected(T) = "$(nameof(T)), a vector of them, " * (T <: Union{Inline, Block} ? "a string, or nothing" : "or nothing")

# The type of node that goes where `x` is: its sum type, or itself.
_family(::Type{T}) where {T} = supertype(T) in _SUMS ? supertype(T) : T

# What a method returned for `x`, a single node (a map's value, if `inmap`):
# `x` for nothing, or a node of its family.
function _replacement(w::_Walker, x, r, inmap::Bool = false)
    r === nothing && return x
    F = _family(typeof(x))
    r isa F && return r
    throw(_wrong(w, x, r, inmap && r isa AbstractVector ?
        "one $(nameof(F)) (a map's value: to delete its key, remove it in the method for the Meta or MetaMap holding it)" :
        "$(nameof(F)) or nothing"))
end

# Where `node` is in a list its method changed (`ctx.container`).
function _find(list::Vector, node)
    i = findfirst(x -> x === node, list)
    i === nothing && throw(ArgumentError(
        "a filter method took its own node out of the list it is in (ctx.container); " *
        "to delete the node, return an empty vector"))
    i
end

function _one(w::_Walker, x::Node, inmap::Bool = false)
    if w.topdown
        r, skip = _call(w, x)
        r === nothing || (x = _replacement(w, x, r, inmap))
        skip || _children(w, x)
        return x
    end
    _children(w, x)
    r, _ = _call(w, x)
    r === nothing ? x : _replacement(w, x, r, inmap)
end

# The list function on `list`: the list, or a new one of what it returned
# (its nodes may hold the old one: Emph(xs) has xs itself); whether to skip
# the elements.
function _whole(w::_Walker, list::Vector, parent, field, path)
    w.lists & _kind(list) == 0x00 && return list, false
    push!(w.stack, (parent, field, nothing, nothing, path))
    try
        r, skip = _call_whole(w, list)
        (r === nothing || r === list) && return list, skip
        items = _as_list(eltype(list), r)  # (new)
        items === nothing && throw(_wrong(w, list, r, _expected(eltype(list))))
        _distinct(items), skip
    finally
        pop!(w.stack)
    end
end

# Walk a list's nodes; returns the list, or the one a list method made.
function _many(w::_Walker, list::Vector{T}, parent, field, path) where {T <: Node}
    if w.topdown
        list, skip = _whole(w, list, parent, field, path)
        skip && return list
    end
    i = 1
    while i <= length(list)
        _push!(w, (parent, field, list, i, _Path(path, i - 1)))
        try
            node = list[i]
            w.topdown || _children(w, node)
            r, skip = _call(w, node)
            # the method may have changed the list itself (ctx.container)
            if !(i <= length(list) && list[i] === node)
                i = _find(list, node)
                w.stack[end] = (parent, field, list, i, _Path(path, i - 1))  # (for what is below it)
            end
            if r === nothing
                w.topdown && !skip && _children(w, node)
                i += 1
                continue
            end
            items = r isa T ? T[r] : _as_list(T, r)
            items === nothing && throw(_wrong(w, node, r, _expected(T)))
            items = _distinct(items)
            # in place, so that the list is as it is now however it is
            # reached (moving what follows: a few milliseconds at 25,000)
            length(items) == 1 ? (list[i] = items[1]) : splice!(list, i, items)
            if w.topdown && !skip
                for k in 0:length(items) - 1
                    w.stack[end] = (parent, field, list, i + k, _Path(path, i - 1 + k))
                    _children(w, list[i + k])
                end
            end
            i += length(items)
        finally
            pop!(w.stack)
        end
    end
    w.topdown ? list : first(_whole(w, list, parent, field, path))
end

# A field's value, or what is in one: a node, a list of nodes, or what
# holds them (a method each: a call decided on the value's type, which is
# fast, where `x isa Vector{<:Node}` was a subtyping on every one).
function _value(w::_Walker, x::Node, parent, field, path)
    _push!(w, (parent, field, nothing, nothing, path))
    try
        return _one(w, x)
    finally
        pop!(w.stack)
    end
end

_value(w::_Walker, x::Vector{<:Node}, parent, field, path) = _many(w, x, parent, field, path)

function _value(w::_Walker, x::Vector, parent, field, path)
    for (i, y) in enumerate(x)
        _holds_nodes(y) || continue
        z = _value(w, y, parent, field, _Path(path, i - 1))
        z === y || (x[i] = z)
    end
    x
end

function _value(w::_Walker, x::OrderedDict, parent, field, path)
    for k in collect(keys(x))  # in its order, as pandoc's
        haskey(x, k) || continue  # a method removed it
        y = x[k]
        if y isa Node  # the map is its container, the key its index
            _push!(w, (parent, field, x, k, _Path(path, k)))
            z = try
                _one(w, y, true)
            finally
                pop!(w.stack)
            end
        else
            _holds_nodes(y) || continue
            z = _value(w, y, parent, field, _Path(path, k))
        end
        z === y || (x[k] = z)
    end
    x
end

function _value(w::_Walker, x::Tuple, parent, field, path)
    ys = Any[_holds_nodes(y) ? _value(w, y, parent, field, _Path(path, i - 1)) : y for (i, y) in enumerate(x)]
    all(ys[i] === x[i] for i in eachindex(ys)) || return typeof(x)(Tuple(ys))
    x
end

# Whether a value may hold a node, by its type: the walk doesn't go into
# one that can't (an Attr's strings, a Target).
_holds_nodes(x) = _holds(typeof(x))
_holds(::Type{<:Node}) = true
_holds(::Type{Vector{T}}) where {T} = _holds(T)
_holds(::Type{OrderedDict{K, V}}) where {K, V} = _holds(V)
_holds(::Type{T}) where {T <: Tuple} = _holds_any(fieldtypes(T)...)
_holds_any() = false  # (not `any`: this way it is decided as it compiles)
_holds_any(T, rest...) = _holds(T) || _holds_any(rest...)
_holds(::Type) = false

function _children(w::_Walker, x::T; skip::Union{Nothing, Symbol} = nothing,
                   after::Union{Nothing, Symbol} = nothing, then = nothing) where {T <: Node}
    for f in _names(T)
        f === skip && continue
        v = getfield(x, f)
        if _holds_nodes(v)
            z = _value(w, v, x, f, _Path(isempty(w.stack) ? nothing : w.stack[end][5], f))
            z === v || setfield!(x, f, z)
        end
        f === after && then(x)
    end
end

# Whether `f` has a method for some node of type `T`.
_handles(@nospecialize(f), T) = any(m -> typeintersect(_first(m), T) !== Union{}, methods(f))

# Whether `f` has a method of its own for `T`, not one for anything.
_handles_own(@nospecialize(f), T) = any(m -> (p = _first(m); p !== Any && typeintersect(p, T) !== Union{}), methods(f))

# Whether `f` has a method for a node that isn't an Inline, a Block or the document.
_handles_other(@nospecialize(f)) = any(methods(f)) do m
    p = _first(m)
    typeintersect(p, Node) !== Union{} && !(p <: Union{Inline, Block, Pandoc})
end

"""
    walk!(f, doc; traverse = :typewise, format = nothing)
    walk!(f, fragment; ...)

Call `f(x, ctx)` (or `f(x)`) on every node in `doc`, and `doc` itself,
where `f` has a method for `x`: define methods for the node types to
change, and the most specific one is called, as Julia dispatches. `f`
returns `nothing` to keep the node (changed in place or not), a node to
replace it, or, in a list, a vector of nodes to splice in its place
(empty: delete). As in pandoc's Lua filters, a method for `Vector{Inline}`
or `Vector{Block}` is called on every list of them, and one for
`Panir.Meta` on the metadata (methods for anything don't count; `Meta`
alone is `Base.Meta` outside `Panir`); each returns a replacement, or
`nothing`. What a method returns converts as pandoc's Lua converts it (a
string is its words where inlines go, Plain text where blocks go; an
inline a `Plain` where a block goes); anything else is an `ASTTypeError`
that names the method and the place.

A fragment is any other node, or a `Vector{Inline}` or `Vector{Block}`: as
Lua's `el:walk{...}`, the methods apply to what is in it but not to the
node itself, a list's method also to the list itself, and the metadata and
`Pandoc` methods not at all. Unlike Lua, the fragment is changed in place
(a list too), and returned; `ctx.path` is from it, `ctx.doc` `nothing`.

`traverse` is the order:
- `:typewise` (the default, as pandoc's Lua filters and Haskell's `walk`):
  one walk per kind, each bottom-up: every `Inline`, then every list of
  inlines, then every `Block`, then every list of blocks, then the other
  nodes, then the metadata, then `Pandoc`.
- `:topdown` (Lua's other order, and pandocfilters'): `Pandoc`, the
  metadata, then from the root down, a list before its elements and a node
  before its children, which are walked in its replacement too, unless the
  method calls `skip_children!(ctx)`.
- `:bottomup` (panflute's): one walk, each node after its children, a list
  after its elements, the metadata after what is in it, `Pandoc` last.

`format` is the output format's name, or the whole `Conversion` (then in
`ctx.conversion`); without it, in a filter method, the conversion of the
walk that method is in. Returns the document or its replacement, or the
fragment.

```julia
demote(h::Header) = (h.level += 1; nothing)
shout(s::Str, ctx) = ctx.format == "html" ? Strong(Str(uppercase(s.text))) : nothing
walk!(demote, doc)
```
"""
function walk!(@nospecialize(f), x::Union{Node, Vector{Inline}, Vector{Block}};
               traverse::Symbol = :typewise, format = nothing)
    traverse in (:typewise, :topdown, :bottomup) || throw(ArgumentError(
        "traverse: expected :typewise, :topdown or :bottomup, got $(repr(traverse))"))
    # With the methods there are now: `f`'s may be newer than the caller (a
    # filter script a host just included), and a walk that didn't see them
    # would call none, and say nothing.
    # (a walk a method starts goes on from where the walk it is in is)
    outer = get(task_local_storage(), _WALKER, nothing)
    base = outer === nothing ? 0 : outer.base + length(outer.stack)
    # (and knows its conversion, unless given one: as Lua's FORMAT and
    # PANDOC_READER_OPTIONS, the same everywhere in a filter)
    conversion = format === nothing && outer !== nothing ? outer.conversion : _conversion(format)
    task_local_storage(_WALKER, nothing) do
        Base.invokelatest(_walk!, f, x, traverse, conversion, base)
    end
end

# The task's walker calling methods now, if any.
const _WALKER = :panir_walker

"""
    walk!(filters::AbstractVector, doc; traverse = :typewise, format = nothing)

Several filters in turn, each a whole walk, as pandoc runs a Lua filter
file returning a list of filters: each a function, walked in `traverse`,
or `f => traverse` with its own order. Returns the document (or the
fragment) as the last left it.

```julia
walk!([configure, mark => :topdown], doc)
```
"""
function walk!(filters::AbstractVector, x::Union{Node, Vector{Inline}, Vector{Block}};
               traverse::Symbol = :typewise, format = nothing)
    for f in filters
        x = f isa Pair ? walk!(f.first, x; traverse = f.second, format) : walk!(f, x; traverse, format)
    end
    x
end

"""
    check_unique(x)

Check that no node is in two places of `x` (a document, a node, or a
vector of them): an `ArgumentError` naming the first such node and both
places. A node put in a second place must be a copy (`deepcopy`), or
whatever changes one later changes both; that is the filter's to get
right, and this is for its tests and for debugging (nothing in Panir calls
it).

By identity (`===`): two equal nodes are fine. A vector in two places is
found by the nodes in it; an empty one, holding none, is not. Strings and
numbers can't be changed in place, nor can nodes without fields (`Space`):
they don't count.
"""
function check_unique(x::Union{Node, Vector{Inline}, Vector{Block}})
    seen = IdDict{Node, String}()
    function check(node::Node, ctx)
        fieldcount(typeof(node)) == 0 && return nothing  # (a Space: nothing in it to change)
        here = _format_path(ctx.path)
        first = get!(seen, node, here)
        first == here || throw(ArgumentError("the $(nameof(typeof(node))) at $first is also at $here: " *
                                             "copy it before putting it in a second place"))
        nothing
    end
    # (top-down: a node in itself is found before the walk goes round it)
    walk!(check, x; traverse = :topdown)
    nothing
end

function _walk!(@nospecialize(f), node, traverse::Symbol, conversion::Conversion, base::Int)
    # Nothing here is compiled again for each filter (what calls it is
    # dynamic anyway): no closure holds `f`, whose type it would take.
    s = _Walk(f, traverse === :topdown, conversion, Dict{DataType, Int}(), base)
    nodes, lists = _INLINES | _BLOCKS | _OTHERS, _INLINES | _BLOCKS
    node isa Pandoc || return _fragment!(s, node, traverse === :typewise ? _passes(f) : [(nodes, lists)])
    doc = node
    if s.topdown
        doc, skip = _root(s, doc)  # the method's document, if it returned one, is the one walked
        skip && return doc
        skipmeta = _meta(s, doc)
        _children(_walker(s, doc, nodes, lists), doc; skip = skipmeta ? :meta : nothing)
        return doc
    end
    if traverse === :bottomup
        _children(_walker(s, doc, nodes, lists), doc; after = :meta, then = d -> _meta(s, d))
        return first(_root(s, doc))
    end
    for (wants, lists) in _passes(f)
        _children(_walker(s, doc, wants, lists), doc)
    end
    _meta(s, doc)
    first(_root(s, doc))
end

# What the passes of a walk share.
struct _Walk
    f::Any
    topdown::Bool
    conversion::Conversion
    arity::Dict{DataType, Int}
    base::Int
end

# A walker for a pass, the task's current one from now on.
function _walker(s::_Walk, doc, wants, lists)
    w = _Walker(s.f, s.topdown, doc, s.conversion, _Frame[], s.base, wants, lists, s.arity)
    task_local_storage(_WALKER, w)
    w
end

# The Pandoc method: the document, or its replacement; whether to skip.
function _root(s::_Walk, d::Pandoc)
    w = _walker(s, d, 0xff, 0x00)
    r, skip = _call(w, d)
    r === nothing && return d, skip
    new = _replacement(w, d, r)
    new.api_version = d.api_version  # (the pandoc that gave `d` reads it)
    new, skip
end

# The metadata method; whether to skip what is in the metadata.
function _meta(s::_Walk, d::Pandoc)
    w = _walker(s, d, 0xff, 0x00)
    push!(w.stack, (d, :meta, nothing, nothing, _Path(nothing, :meta)))
    r, skip = _call_whole(w, d.meta)
    r === nothing || r === d.meta || (d.meta = _as_meta(w, d.meta, r))
    skip
end

# A fragment: as Lua's el:walk{}, what is in it (a list's own method too),
# not the node itself; in place.
function _fragment!(s::_Walk, x, passes)
    for (wants, lists) in passes
        w = _walker(s, nothing, wants, lists)
        if x isa Vector
            out = _many(w, x, nothing, :_, nothing)  # (no parent, no field)
            out === x || append!(empty!(x), out)
        else
            _children(w, x)
        end
    end
    x
end

# What a metadata method returned: metadata, converted as pandoc's Lua
# converts it (`doc.meta["draft"] = true`).
function _as_meta(w::_Walker, meta, r)
    r isa AbstractDict || throw(_wrong(w, meta, r, "metadata (a Dict) or nothing"))
    r isa Meta && return r
    try
        _own(Meta, r)
    catch e
        e isa MethodError && e.f === convert || rethrow()
        throw(_wrong(w, meta, r, "metadata (a Dict of what converts to a MetaValue) or nothing"))
    end
end

# The typewise walks `f` needs: which nodes, and which lists, each calls it
# on. A list's walk only for a method that is the list's own: one for
# anything isn't called on lists (`_specific`).
function _passes(@nospecialize(f))
    passes = [
        (_INLINES, 0x00, _handles(f, Inline)),
        (0x00, _INLINES, _handles_own(f, Vector{Inline})),
        (_BLOCKS, 0x00, _handles(f, Block)),
        (0x00, _BLOCKS, _handles_own(f, Vector{Block})),
        (_OTHERS, 0x00, _handles_other(f)),
    ]
    [(wants, lists) for (wants, lists, needed) in passes if needed]
end

"""
    run_filter(f; traverse = :typewise)
    run_filter([f, g => :topdown]; traverse = :typewise)

Run `f` (as in `walk!`), or several filters in turn (as a Lua filter file
returning a list of them), as a pandoc JSON filter: a document on stdin,
to stdout. `ctx.conversion` is what pandoc says of the conversion: the
output format (its first argument, also `ctx.format`), and its
environment.
"""
function run_filter(f; traverse::Symbol = :typewise)
    hand_over(f, traverse) && return nothing
    _run(f, traverse, stdin, stdout, ARGS, ENV)
end

function _run(@nospecialize(f), traverse::Symbol, input::IO, output::IO, args, env)
    doc = parse(read(input, String))
    doc = walk!(f, doc; traverse, format = Conversion(args, env))
    write(output, serialize(doc))
    nothing
end

const _HANDOFF = :panir_handoff

"""
    handoff(run) -> (f, traverse) or nothing

Call `run()`, which runs a filter script, so that the script's
`run_filter(f; traverse)` hands `f` over instead of reading a document from
stdin: for a host that runs filter scripts in its own process, on the
document it has (libpandoc's `pandocjl`). `nothing` if the script called
no `run_filter`. Per task, so scripts may run in several at once.
"""
function handoff(run)
    h = Ref{Any}(nothing)
    task_local_storage(run, _HANDOFF, h)
    h[]
end

"""
    Panir.hand_over(f, traverse) -> Bool

For a function like `run_filter` that runs something else as a filter (as
LibPandoc.jl's `run_filter(::RawFilter)`): in a script run inside
`Panir.handoff`, hands `(f, traverse)` over to it and returns `true`, and
the function is to return without reading stdin; otherwise `false`.
"""
function hand_over(f, traverse::Symbol)
    h = get(task_local_storage(), _HANDOFF, nothing)
    h === nothing && return false
    h[] = (f, traverse)
    true
end

const _QUOTES = Dict(SingleQuote => ("‘", "’"), DoubleQuote => ("“", "”"))

"""
    stringify(x)

The text of a node or nodes, without markup, as pandoc's Lua
`pandoc.utils.stringify`: a document's is its inlines' (its metadata's
too, but no `MetaString` or `MetaBool`); metadata's, or a `MetaValue`'s,
has its strings and booleans too; maps go in their order.
"""
stringify(x) = (io = IOBuffer(); _text(io, x); String(take!(io)))

_text(io, x::AbstractVector) = foreach(y -> _text(io, y), x)
_text(io, x::Tuple) = foreach(y -> _text(io, y), x)
_text(io, x::AbstractDict) = foreach(v -> _text(io, v), values(x))  # in its order, as pandoc's
_text(io, x) = nothing
_text(io, x::Union{Str, Code, Math, MetaString}) = print(io, x.text)
_text(io, ::Union{Space, SoftBreak, LineBreak}) = print(io, " ")
_text(io, x::RawInline) = x.format == "html" && startswith(x.text, "<br") && print(io, " ")
_text(io, ::Note) = nothing
_text(io, x::Cite) = _text(io, x.content)
_text(io, x::MetaBool) = print(io, x.value ? "true" : "false")
# a document's: its inlines' text (pandoc queries it for inlines)
function _text(io, d::Pandoc)
    foreach(v -> _inlines_text(io, v), values(d.meta))
    _text(io, d.blocks)
end
_inlines_text(io, x::Union{MetaInlines, MetaBlocks}) = _text(io, x.content)
_inlines_text(io, x::MetaList) = foreach(y -> _inlines_text(io, y), x.content)
_inlines_text(io, x::MetaMap) = foreach(v -> _inlines_text(io, v), values(x.content))
_inlines_text(io, ::Union{MetaString, MetaBool}) = nothing
function _text(io, x::Quoted)
    l, r = _QUOTES[x.quote_type]
    print(io, l); _text(io, x.content); print(io, r)
end
function _text(io, x::T) where {T <: Node}
    for f in _names(T)
        f === :attr || _text(io, getfield(x, f))
    end
end
