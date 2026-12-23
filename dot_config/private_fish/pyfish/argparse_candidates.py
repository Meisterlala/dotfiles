#!/usr/bin/python3
"""Read literal argparse declarations; never import or run the target."""

import json
import os
import re
import stat
import sys
import time
import zlib

MAX_SOURCE = 512 * 1024
MAX_ENTRY = 128 * 1024
CACHE_SLOTS = 256
CACHE_VERSION = 6
MAX_DEPENDENCIES = 8
CLEANUP_INTERVAL = 60 * 60
PENDING_MAX_AGE = 24 * 60 * 60
MAX_STATIC_ITEMS = 256
MAX_STATIC_TEXT = 4096
UNKNOWN = object()
FLAG = re.compile(r"(?:--[A-Za-z0-9][A-Za-z0-9_-]*|-[A-Za-z0-9])\Z")


class Option:
    def __init__(self, flags, arity, choices=(), help="", group=None, hidden=False):
        self.flags = flags
        self.arity = arity
        self.choices = choices
        self.help = help
        self.group = group
        self.hidden = hidden


class Parser:
    def __init__(self):
        self.options = []
        self.positionals = []
        self.children = {}


class Subparsers:
    def __init__(self, parent):
        self.parent = parent


class Factory:
    def __init__(self, owner, roots=()):
        self.owner = owner
        self.roots = roots
        self.called = False


class Module:
    def __init__(self, values, bindings):
        self.values = values
        self.bindings = bindings


def help_text(value):
    value = " ".join(value.split())[:160] if isinstance(value, str) else ""
    return value if clean_text(value, 160) else ""


def new_parser(add_help=True):
    parser = Parser()
    if add_help is True:
        parser.options.append(Option(("-h", "--help"), 0, help="Show help"))
    return parser


def clean_text(value, limit):
    # Never send terminal control characters or TSV delimiters to Fish.
    return isinstance(value, str) and 0 < len(value) <= limit and value.isprintable()


def static_value(node, names, depth=0, budget=None):
    """Interpret a small AST allowlist over inert values, not Python code."""
    if budget is None:
        budget = [4096]
    budget[0] -= 1
    if depth >= 24 or budget[0] <= 0:
        return UNKNOWN

    def value(child):
        return static_value(child, names, depth + 1, budget)

    if isinstance(node, ast.Constant):
        item = node.value
        if type(item) in (float, bool, type(None)) or type(item) is int and item.bit_length() <= 64:
            return item
        if type(item) is str and len(item) <= MAX_STATIC_TEXT:
            return item
    elif isinstance(node, ast.Name):
        item = names.get(node.id, UNKNOWN)
        return UNKNOWN if isinstance(item, Module) else item
    elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        module = names.get(node.value.id)
        if isinstance(module, Module):
            item = module.values.get(node.attr, UNKNOWN)
            return UNKNOWN if isinstance(item, Module) else item
    elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        items = static_sequence(node.elts, value)
        if items is UNKNOWN or isinstance(node, ast.Tuple):
            return items
        if isinstance(node, ast.List):
            return list(items)
        if all(type(item) in (str, int, float, bool, type(None)) for item in items):
            return frozenset(items)
    elif isinstance(node, ast.Dict) and len(node.keys) <= MAX_STATIC_ITEMS:
        entries = {}
        for key_node, val_node in zip(node.keys, node.values, strict=True):
            key, item = value(key_node), value(val_node)
            if type(key) not in (str, int, float) or item is UNKNOWN:
                return UNKNOWN
            entries[key] = item
        return entries
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = value(node.left), value(node.right)
        if type(left) is type(right) is str and len(left) + len(right) <= MAX_STATIC_TEXT:
            return left + right
        if type(left) is type(right) and type(left) in (list, tuple) and len(left) + len(right) <= MAX_STATIC_ITEMS:
            return left + right
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left, right = value(node.left), value(node.right)
        if type(left) is type(right) is dict and len(left) + len(right) <= MAX_STATIC_ITEMS:
            return left | right
    elif isinstance(node, ast.Compare) and len(node.ops) == 1:
        left, right = value(node.left), value(node.comparators[0])
        if type(left) in (str, int, bool, float, type(None)) and type(right) in (str, int, bool, float, type(None)):
            if isinstance(node.ops[0], ast.Eq):
                return left == right
            if isinstance(node.ops[0], ast.NotEq):
                return left != right
        if type(left) in (str, int, bool, float) and type(right) in (tuple, list, dict, frozenset):
            if isinstance(node.ops[0], ast.In):
                return left in right
            if isinstance(node.ops[0], ast.NotIn):
                return left not in right
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        item = value(node.operand)
        if type(item) in (int, float):
            return -item if isinstance(node.op, ast.USub) else item
    elif isinstance(node, ast.Subscript):
        container, key = value(node.value), value(node.slice)
        if type(container) in (tuple, list, str) and type(key) is int and -len(container) <= key < len(container):
            return container[key]
        if type(container) is dict and type(key) in (str, int, float):
            return container.get(key, UNKNOWN)
    elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
          and node.func.attr in ("keys", "items") and not node.args and not node.keywords):
        table = value(node.func.value)
        # These are Python dicts we built, not objects obtained from the script.
        if type(table) is dict:
            return tuple(table) if node.func.attr == "keys" else tuple(table.items())
    elif isinstance(node, (ast.ListComp, ast.SetComp)) and len(node.generators) == 1:
        generator = node.generators[0]
        items = value(generator.iter)
        if not generator.is_async and type(items) in (tuple, list, dict, frozenset):
            results = []
            for item in items:
                frame = names.copy()
                if not unpack(generator.target, item, frame):
                    return UNKNOWN
                conditions = [static_value(test, frame, depth + 1, budget) for test in generator.ifs]
                if any(type(test) is not bool for test in conditions):
                    return UNKNOWN
                if not all(conditions):
                    continue
                result = static_value(node.elt, frame, depth + 1, budget)
                if result is UNKNOWN:
                    return UNKNOWN
                results.append(result)
            if isinstance(node, ast.ListComp):
                return results
            if all(type(item) in (str, int, float, bool, type(None)) for item in results):
                return frozenset(results)
    elif isinstance(node, ast.JoinedStr):
        parts, length = [], 0
        for part in node.values:
            if isinstance(part, ast.FormattedValue) and part.conversion == -1 and part.format_spec is None:
                item = value(part.value)
                if type(item) in (int, float, bool):
                    item = str(item)
            else:
                item = value(part)
            if type(item) is not str or length + len(item) > MAX_STATIC_TEXT:
                return UNKNOWN
            length += len(item)
            parts.append(item)
        return "".join(parts)
    # No generic calls, attributes, comprehensions, imports, or evaluation.
    return UNKNOWN


def static_sequence(nodes, value):
    items = []
    for node in nodes:
        if isinstance(node, ast.Starred):
            chunk = value(node.value)
            if type(chunk) not in (tuple, list):
                return UNKNOWN
        else:
            item = value(node)
            if item is UNKNOWN:
                return UNKNOWN
            chunk = (item,)
        if len(items) + len(chunk) > MAX_STATIC_ITEMS:
            return UNKNOWN
        items.extend(chunk)
    return tuple(items)


def choice_values(items):
    if type(items) not in (tuple, list, dict, frozenset):
        return ()
    choices = tuple(str(item) for item in items if type(item) in (str, int, float)
                    and clean_text(str(item), 128) and not str(item).startswith("-"))
    return tuple(sorted(choices)) if type(items) is frozenset else choices


def unpack(target, item, names):
    if isinstance(target, ast.Name):
        names[target.id] = item
        return True
    if isinstance(target, (ast.Tuple, ast.List)) and type(item) in (tuple, list) and len(target.elts) == len(item):
        return all(unpack(node, value, names) for node, value in zip(target.elts, item, strict=True))
    return False


def extract(tree, sources):
    parsers = []
    next_group = 0
    declaration_budget = 4096
    statement_budget = 100_000
    exports = {}
    imported_roots = set()
    active = {os.path.basename(sources.path).removesuffix(".py")}
    cyclic = False
    ambiguous = False

    def module_exports(name):
        nonlocal cyclic
        if name in active:
            cyclic = True
            return {}, {}
        if name not in exports:
            exports[name] = ({}, {})
            tree = sources.read(name)
            if tree is not None:
                before = len(parsers)
                active.add(name)
                result = scan(tree.body, set(), {}, {}, {}, is_main=False, top_level=True)
                active.remove(name)
                imported_roots.update(parsers[before:])
                del parsers[before:]
                if isinstance(result, tuple) and len(result) == 2:
                    exports[name] = result
        return exports[name]

    def scan(body, modules, symbols, bindings, constants, *, is_main, top_level=False, share_scope=False):
        nonlocal next_group, declaration_budget, statement_budget, ambiguous
        if not share_scope:
            modules, symbols, bindings, constants = modules.copy(), symbols.copy(), bindings.copy(), constants.copy()

        def value(node):
            return static_value(node, constants)

        def symbol(node):
            if isinstance(node, ast.Name):
                return symbols.get(node.id)
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in modules:
                return node.attr

        def forget(name):
            item = constants.pop(name, UNKNOWN)
            if type(item) in (Module, tuple, list, dict, frozenset):
                for alias in [key for key, val in constants.items() if val is item]:
                    constants.pop(alias)

        def invalidate(node):
            if not constants:
                return
            for part in ast.walk(node):
                if isinstance(part, ast.Name) and isinstance(part.ctx, (ast.Store, ast.Del)):
                    constants.pop(part.id, None)
                elif isinstance(part, ast.Call):
                    fn = part.func
                    if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.attr not in ("keys", "items"):
                        forget(fn.value.id)
                    for arg in (*part.args, *(kw.value for kw in part.keywords)):
                        if isinstance(arg, ast.Starred):
                            arg = arg.value
                        if isinstance(arg, ast.Name):
                            forget(arg.id)
                elif (isinstance(part, (ast.Subscript, ast.Attribute)) and isinstance(part.ctx, (ast.Store, ast.Del))
                      and isinstance(part.value, ast.Name)):
                    forget(part.value.id)

        def select(owner):
            if is_main and isinstance(owner, tuple) and owner[0] in imported_roots and owner[0] not in parsers:
                parsers.append(owner[0])
            return owner

        def lookup(node):
            if isinstance(node, ast.Name):
                return bindings.get(node.id)
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                module = constants.get(node.value.id)
                if isinstance(module, Module):
                    return module.bindings.get(node.attr)

        def owner_of(node):
            nonlocal next_group, declaration_budget, ambiguous
            if isinstance(node, (ast.Name, ast.Attribute)):
                binding = lookup(node)
                return select(binding) if isinstance(binding, (tuple, Subparsers)) else None
            if not isinstance(node, ast.Call) or declaration_budget <= 0:
                return None
            fn = node.func
            if not node.args and not node.keywords:
                factory = lookup(fn)
                if isinstance(factory, Factory):
                    # Reusing a static graph for separate runtime instances would
                    # merge their declarations. Decline rather than share it.
                    if factory.called and factory.roots:
                        ambiguous = True
                    factory.called = True
                    parsers.extend(root for root in factory.roots if root not in parsers)
                    return select(factory.owner)
            kw = {x.arg: x.value for x in node.keywords}
            if None in kw:
                return None  # arbitrary **kwargs can change the parser's structure
            if symbol(fn) == "ArgumentParser" and "prefix_chars" not in kw:
                declaration_budget -= 1
                parser = new_parser(value(kw["add_help"]) if "add_help" in kw else True)
                parsers.append(parser)
                return parser, None
            if isinstance(fn, ast.Attribute) and fn.attr in {
                "add_argument_group", "add_mutually_exclusive_group", "add_subparsers", "add_parser"
            }:
                source = owner_of(fn.value)
                if isinstance(source, tuple):
                    if fn.attr == "add_argument_group":
                        return source
                    if fn.attr == "add_mutually_exclusive_group":
                        next_group += 1
                        return source[0], next_group
                    if fn.attr == "add_subparsers":
                        return Subparsers(source[0])
                if isinstance(source, Subparsers) and fn.attr == "add_parser" and node.args and "prefix_chars" not in kw:
                    name = value(node.args[0])
                    if type(name) is str and re.fullmatch(r"[\w][\w.-]{0,63}", name):
                        declaration_budget -= 1
                        child = new_parser(value(kw["add_help"]) if "add_help" in kw else True)
                        for alias in (name, *choice_values(value(kw.get("aliases")))):
                            if re.fullmatch(r"[\w][\w.-]{0,63}", alias):
                                if alias in source.parent.children:
                                    ambiguous = True
                                source.parent.children[alias] = child, help_text(value(kw.get("help")))
                        return child, None

        def add_argument(call):
            nonlocal declaration_budget
            fn = call.func
            if not isinstance(fn, ast.Attribute) or fn.attr != "add_argument" or declaration_budget <= 0:
                return False
            owner = owner_of(fn.value)
            if not isinstance(owner, tuple):
                return False
            declaration_budget -= 1
            flags = static_sequence(call.args, value)
            if flags is UNKNOWN or not flags or not all(type(flag) is str and flag for flag in flags):
                return True
            positional = len(flags) == 1 and not flags[0].startswith("-")
            if not positional and not all(FLAG.fullmatch(flag) for flag in flags):
                return True
            kw = {x.arg: x.value for x in call.keywords}
            description = kw.get("help")
            if None in kw:
                return True
            hidden = symbol(description) == "SUPPRESS"
            action_node = kw.get("action")
            action = value(action_node) if action_node is not None else "store"
            if symbol(action_node) == "BooleanOptionalAction":
                action = "store_true"
                flags += tuple(f"--no-{flag[2:]}" for flag in flags if flag.startswith("--"))
            if action in ("store_true", "store_false", "store_const", "append_const", "count", "help", "version"):
                arity = 0
            elif action in ("store", "append", "extend"):
                arity = value(kw.get("nargs")) if "nargs" in kw else 1
                if not (type(arity) is int and 0 <= arity <= 100 or arity in ("?", "*", "+")):
                    arity = None
            else:
                arity = None  # Unknown action: offer the flag, but do not assume its argument structure.
            parser, group = owner
            destination = parser.positionals if positional else parser.options
            destination.append(Option(flags, arity, () if hidden else choice_values(value(kw.get("choices"))),
                                      help_text(value(description)), group, hidden))
            return True

        for statement in body:
            statement_budget -= 1
            if declaration_budget <= 0 or statement_budget <= 0:
                return
            if isinstance(statement, (ast.Import, ast.ImportFrom)):
                imported_values, imported_bindings = {}, {}
                is_from = isinstance(statement, ast.ImportFrom)
                if (is_from and statement.level == 0 and statement.module
                        and re.fullmatch(r"[A-Za-z_]\w*", statement.module)
                        and statement.module not in sys.stdlib_module_names):
                    imported_values, imported_bindings = module_exports(statement.module)
                for alias in statement.names:
                    name = alias.asname or alias.name.split(".", 1)[0]
                    constants.pop(name, None)
                    bindings.pop(name, None)
                    modules.discard(name)
                    symbols.pop(name, None)
                    if not is_from and alias.name == "argparse" and not sources.present("argparse"):
                        modules.add(name)
                    elif is_from and statement.level == 0 and statement.module == "argparse" and not sources.present("argparse"):
                        symbols[name] = alias.name
                    else:
                        if alias.name in imported_values:
                            constants[name] = imported_values[alias.name]
                        if alias.name in imported_bindings:
                            bindings[name] = imported_bindings[alias.name]
                        if not is_from and re.fullmatch(r"[A-Za-z_]\w*", alias.name) and alias.name not in sys.stdlib_module_names:
                            values, members = module_exports(alias.name)
                            if values or members:
                                constants[name] = Module(values, members)
            elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                parameters = {param.arg for param in (
                    *statement.args.posonlyargs, *statement.args.args, *statement.args.kwonlyargs,
                    statement.args.vararg, statement.args.kwarg
                ) if param is not None}
                supported = isinstance(statement, ast.FunctionDef) and not parameters and not statement.decorator_list
                before = len(parsers)
                returned = scan(statement.body, modules - parameters,
                                {name: item for name, item in symbols.items() if name not in parameters},
                                {name: item for name, item in bindings.items() if isinstance(item, Factory)},
                                {name: item for name, item in constants.items() if not isinstance(item, Module)},
                                is_main=is_main) if supported else None
                roots = tuple(parsers[before:])
                del parsers[before:]
                constants.pop(statement.name, None)
                bindings.pop(statement.name, None)
                symbols.pop(statement.name, None)
                modules.discard(statement.name)
                if supported:
                    bindings[statement.name] = Factory(returned.owner if isinstance(returned, Factory) else None, roots)
            elif isinstance(statement, ast.Return):
                return Factory(owner_of(statement.value))
            elif isinstance(statement, ast.If):
                test = statement.test
                condition = value(test)
                if (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__"
                        and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Eq, ast.NotEq))
                        and value(test.comparators[0]) == "__main__"):
                    condition = is_main == isinstance(test.ops[0], ast.Eq)
                # Never union the options of runtime-dependent branches.
                if type(condition) in (str, int, float, bool, type(None), tuple, list, dict, frozenset):
                    branch = scan(statement.body if condition else statement.orelse, modules, symbols, bindings, constants,
                                  is_main=is_main, share_scope=True)
                    if isinstance(branch, Factory):
                        return branch
                else:
                    # If a branch can replace a tracked parser or argparse alias,
                    # declarations after it no longer have a provable owner.
                    tracked = set(bindings) | modules | symbols.keys()
                    if any(isinstance(part, ast.Name) and isinstance(part.ctx, (ast.Store, ast.Del))
                           and part.id in tracked for part in ast.walk(statement)):
                        ambiguous = True
                    invalidate(statement)
            elif isinstance(statement, ast.Try) and not statement.orelse and not statement.finalbody:
                # Recognize the normal path of a guarded entry-point call only.
                if (len(statement.body) == 1 and isinstance(statement.body[0], ast.Expr)
                        and isinstance(call := statement.body[0].value, ast.Call)
                        and not call.args and not call.keywords and isinstance(lookup(call.func), Factory)):
                    owner_of(call)
                else:
                    invalidate(statement)
            elif isinstance(statement, ast.For):
                sequence = value(statement.iter)
                if type(sequence) in (tuple, list, dict) and not any(
                    isinstance(node, (ast.Break, ast.Continue)) for node in ast.walk(statement)
                ):
                    # Walk declarative loop bodies over bounded, inert data. No runtime iteration.
                    for item in sequence:
                        declaration_budget -= 1
                        if declaration_budget <= 0 or statement_budget <= 0:
                            break
                        frame = constants.copy()
                        if unpack(statement.target, item, frame):
                            scan(statement.body, modules, symbols, bindings, frame, is_main=is_main)
                invalidate(statement)
            elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
                targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                expression = statement.value
                item = value(expression)
                handled = isinstance(expression, ast.Call) and add_argument(expression)
                owner = owner_of(expression) if not handled else None
                if (not all(isinstance(target, ast.Name) for target in targets)
                        or isinstance(expression, ast.Call) and not handled and owner is None):
                    invalidate(statement)
                for target in targets:
                    if isinstance(target, ast.Name):
                        constants.pop(target.id, None)
                        bindings.pop(target.id, None)
                        symbols.pop(target.id, None)
                        modules.discard(target.id)
                        if owner:
                            bindings[target.id] = owner
                    if item is not UNKNOWN:
                        unpack(target, item, constants)
            elif isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
                if not add_argument(statement.value):
                    call = statement.value
                    if not call.args and not call.keywords and isinstance(lookup(call.func), Factory):
                        owner_of(call)
                    else:
                        invalidate(statement)
            else:
                invalidate(statement)
        if top_level:
            return constants, bindings

    scan(tree.body, set(), {}, {}, {}, is_main=True)
    def unambiguous(parser, visited):
        if parser in visited:
            return True
        visited.add(parser)
        seen = set()
        for option in parser.options:
            if seen.intersection(option.flags):
                return False
            seen.update(option.flags)
        return all(unambiguous(child, visited) for child, _ in parser.children.values())

    # Do not combine independent parsers or guess how duplicate flags resolve.
    if not cyclic and not ambiguous and declaration_budget > 0 and statement_budget > 0 and len(parsers) == 1:
        parser = parsers[0]
        if (parser.positionals or parser.children or any(opt.flags != ("-h", "--help") for opt in parser.options)) and unambiguous(parser, set()):
            return parser


def candidates(parser, previous, current):
    def flags(node):
        return {flag: opt for opt in node.options for flag in opt.flags}

    def option_tokens(token, by_flag):
        name, sep, _ = token.partition("=")
        if name in by_flag:
            return [(by_flag[name], bool(sep))]
        if token.startswith("--") or len(token) < 3:
            return []
        # Short switches can be clustered; the first value-taking flag owns the rest.
        options = []
        for index, short in enumerate(token[1:], 2):
            option = by_flag.get("-" + short)
            if option is None:
                return []
            options.append((option, bool(option.arity) and index < len(token)))
            if option.arity != 0:
                break
        return options

    def consume(arity):
        if isinstance(arity, int):
            return max(0, arity - 1)
        if arity == "?":
            return 0
        return "*" if arity == "+" else arity

    by_flag = flags(parser)
    groups = set()
    pending = None
    remaining = 0
    position = taken = 0
    end_options = False

    def missing_required_value():
        return pending is not None and (isinstance(remaining, int) or remaining == "+")

    def looks_like_option(token):
        if len(token) < 2 or not token.startswith("-"):
            return False
        return not re.fullmatch(r"-(?:\d+(?:\.\d*)?|\.\d+)", token) or token in by_flag

    for token in previous:
        if not end_options and (token == "--" or looks_like_option(token)) and missing_required_value():
            return False, []
        if not end_options and token == "--":
            end_options = True
            pending = None
        elif not end_options and looks_like_option(token):
            tokens = option_tokens(token, by_flag)
            if not tokens:
                return False, []
            for opt, attached in tokens:
                if opt.arity is None or attached and (not opt.arity or isinstance(opt.arity, int) and opt.arity > 1):
                    return False, []
                if opt.group is not None:
                    if opt.group in groups and (pending is not opt):
                        # Repeated members are legal, but tracking is deliberately conservative.
                        return False, []
                    groups.add(opt.group)
                # An explicit value (`--flag=value` or `-fvalue`) finishes
                # this occurrence even when the flag accepts multiple values.
                remaining = 0 if attached else opt.arity
                pending = opt if remaining else None
        elif pending:
            remaining = consume(remaining)
            if not remaining:
                pending = None
        elif position < len(parser.positionals):
            arity = parser.positionals[position].arity
            taken += 1
            if arity == "?" or isinstance(arity, int) and taken >= arity:
                position, taken = position + 1, 0
        elif token in parser.children:
            parser, _ = parser.children[token]
            by_flag = flags(parser)
            groups.clear()
            position = taken = 0
        elif parser.children:
            # Unknown or dynamically constructed subcommand: don't guess scope.
            return False, []

    if not end_options and looks_like_option(current) and missing_required_value():
        return False, []
    name, sep, _ = current.partition("=")
    if not end_options and sep and name in by_flag:
        opt = by_flag[name]
        choices = opt.choices if opt.arity in (1, "?", "*", "+") and opt.group not in groups else ()
        return bool(choices), [(f"{name}={choice}", "") for choice in choices]
    if pending and not looks_like_option(current):
        return bool(pending.choices), [(choice, "") for choice in pending.choices]
    results = []
    exclusive = False
    if end_options or not current.startswith("-"):
        if position < len(parser.positionals):
            choices = parser.positionals[position].choices
            exclusive = bool(choices)
            results.extend((choice, "") for choice in choices)
        elif parser.children:
            exclusive = True
            results.extend((child, description) for child, (_, description) in parser.children.items())
    if not end_options and (not current or current.startswith("-")):
        results.extend((flag, opt.help) for flag, opt in by_flag.items()
                       if flag.startswith(current) and not opt.hidden and opt.group not in groups)
        if not current and results and position >= len(parser.positionals):
            exclusive = True  # No free-form argument is expected here.
    return exclusive, results


def encode(parser):
    if parser is None:
        return []
    # Store each subparser once, regardless of how many aliases it has.
    records, ids = [], {}

    def visit(node):
        key = id(node)
        if key not in ids:
            ids[key] = len(records)
            records.append(None)
            records[ids[key]] = [
                [vars(option) for option in node.options],
                [vars(option) for option in node.positionals],
                [[name, visit(child), help] for name, (child, help) in node.children.items()],
            ]
        return ids[key]

    visit(parser)
    return records


def decode(records):
    def options_from(items, *, positional):
        if type(items) is not list:
            raise ValueError("bad cached options")
        options = [Option(**data) for data in items]
        for opt in options:
            if (type(opt.flags) is not list or not opt.flags
                    or not all(clean_text(flag, MAX_STATIC_TEXT) if positional else
                               isinstance(flag, str) and FLAG.fullmatch(flag) for flag in opt.flags)
                    or not (opt.arity is None or type(opt.arity) is int and 0 <= opt.arity <= 100
                            or opt.arity in ("?", "*", "+"))
                    or type(opt.choices) is not list or not all(clean_text(choice, 128) for choice in opt.choices)
                    or type(opt.hidden) is not bool
                    or not (opt.help == "" or clean_text(opt.help, 160))
                    or not (opt.group is None or type(opt.group) is int and 0 < opt.group <= 4096)):
                raise ValueError("bad cached option")
        return options

    if type(records) is not list or len(records) > 4096:
        raise ValueError("bad cached schema")
    if not records:
        return None
    nodes = [Parser() for _ in records]
    for node_id, (options, positionals, children) in enumerate(records):
        node = nodes[node_id]
        node.options = options_from(options, positional=False)
        node.positionals = options_from(positionals, positional=True)
        if type(children) is not list:
            raise ValueError("bad cached subcommands")
        for name, index, description in children:
            if (not isinstance(name, str) or not re.fullmatch(r"[\w][\w.-]{0,63}", name)
                    or name in node.children or type(index) is not int or not node_id < index < len(nodes)
                    or not (description == "" or clean_text(description, 160))):
                raise ValueError("bad cached subcommand")
            node.children[name] = nodes[index], description
    return nodes[0]


def cleanup_pending(directory):
    """Occasionally remove abandoned staging files without locking the cache."""
    now = time.time()
    marker = os.path.join(directory, ".cleanup")
    try:
        if os.stat(marker, follow_symlinks=False).st_mtime > now - CLEANUP_INTERVAL:
            return
    except FileNotFoundError:
        pass
    except OSError:
        return
    try:
        fd = os.open(marker, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                return
            os.utime(fd, None)
        finally:
            os.close(fd)
        # Two sessions may sweep at once. Unlink races are harmless, and a
        # writer can never publish a partial entry even if its staging file
        # was removed after being stalled for more than a day.
        with os.scandir(directory) as entries:
            for entry in entries:
                if not re.fullmatch(r"\.pending-[0-9a-f]{32}", entry.name):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                    if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                            and info.st_mtime <= now - PENDING_MAX_AGE):
                        os.unlink(entry.path)
                except OSError:
                    pass
    except OSError:
        pass  # Cache cleanup must never prevent completion.


def cache_path(directory, path):
    if not os.path.isabs(directory):
        return None
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        info = os.stat(directory, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return None
        cleanup_pending(directory)
        slot = zlib.crc32(os.fsencode(path)) % CACHE_SLOTS
        # The checksum only selects a slot; hits verify the full path.
        return os.path.join(directory, f"{slot:02d}.json")
    except OSError:
        return None


def cache_read(entry, stamp, sources):
    with os.fdopen(os.open(entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("unsafe cache entry")
        data = stream.read(MAX_ENTRY + 1)
    if len(data) > MAX_ENTRY:
        raise ValueError("oversized cache entry")
    saved, records, dependencies = json.loads(data)
    if saved != stamp or not sources.valid(dependencies):
        raise ValueError("stale cache entry")
    return decode(records)


def cache_write(entry, stamp, parser, dependencies):
    temporary = None
    try:
        data = bytearray()
        for chunk in json.JSONEncoder(separators=(",", ":")).iterencode([stamp, encode(parser), dependencies]):
            data.extend(chunk.encode("ascii"))
            if len(data) > MAX_ENTRY:
                return
        # Unique staging files plus same-directory replace let unrelated Fish
        # sessions read or write concurrently without locks or partial JSON.
        scratch = os.path.join(os.path.dirname(entry), ".pending-" + os.urandom(16).hex())
        fd = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        temporary = scratch
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(temporary, entry)
        temporary = None
    except (OSError, RecursionError, ValueError):
        pass  # An unavailable cache must not disable completion.
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def file_stamp(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


class Sources:
    """Resolve only simple sibling modules; never use Python's import machinery."""

    def __init__(self, path, imports):
        self.imports = imports == "siblings"
        self.path = os.path.realpath(path)
        self.directory = os.path.dirname(self.path)
        self.dependencies = {}
        self.remaining = MAX_SOURCE  # Extra bytes across all dependencies combined.
        self.overflow = False

    def state(self, name):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_]\w*", name):
            raise ValueError("invalid module name")
        path = os.path.join(self.directory, name + ".py")
        # Do not model package resolution, even if a same-named .py exists.
        if os.path.lexists(os.path.join(self.directory, name)):
            return ["package"]
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return ["missing"]
        if not stat.S_ISREG(info.st_mode):
            return ["not-regular"]
        return ["file", *file_stamp(info)]

    def note(self, name):
        if not self.imports:
            return ["missing"]
        if name not in self.dependencies:
            if len(self.dependencies) == MAX_DEPENDENCIES:
                self.overflow = True
                return ["untracked"]
            self.dependencies[name] = self.state(name)
        return self.dependencies[name]

    def present(self, name):
        return self.note(name) != ["missing"]

    def valid(self, dependencies):
        return (type(dependencies) is dict and len(dependencies) <= MAX_DEPENDENCIES
                and all(self.state(name) == state for name, state in dependencies.items()))

    def read(self, name):
        state = self.note(name)
        path = os.path.join(self.directory, name + ".py")
        if state[0] != "file" or path == self.path or state[3] > self.remaining:
            return None
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or state[1:] != file_stamp(info):
                    return None
                data = source.read(self.remaining + 1)
                if state[1:] != file_stamp(os.fstat(source.fileno())):
                    return None
            self.remaining -= len(data)
            return ast.parse(data, filename=path) if self.remaining >= 0 else None
        except (OSError, ValueError, SyntaxError, RecursionError):
            return None


def read_schema(path, directory, imports="siblings"):
    global ast  # Loaded only on cache misses; schema decoding does not need it.
    # Fish passes a path as data. Bound the read and reject pipes/devices; a
    # nonblocking open plus fstat also covers replacement between stat and open.
    if not os.path.isabs(path) or not path.endswith(".py") or not stat.S_ISREG(os.stat(path).st_mode):
        return None
    sources = Sources(path, imports)
    fd = os.open(sources.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SOURCE:
            return None
        identity = file_stamp(info)

        def still_current():
            return file_stamp(os.stat(path)) == identity

        key = cache_path(directory, sources.path)
        if key:
            entry = key
            stamp = [CACHE_VERSION, sources.path, sources.imports, *identity]
            try:
                parser = cache_read(entry, stamp, sources)
                return parser if still_current() else None
            except (OSError, ValueError, TypeError, IndexError, KeyError, RecursionError):
                pass
        data = source.read(MAX_SOURCE + 1)
        if len(data) > MAX_SOURCE:
            return None
        try:
            import ast

            parser = extract(ast.parse(data, filename=path), sources)
        except (ValueError, SyntaxError, RecursionError):
            parser = None
        if not still_current() or not sources.valid(sources.dependencies):
            return None
        if key and not sources.overflow:
            cache_write(entry, stamp, parser, sources.dependencies)
        return parser


def main():
    directory, path, imports, current, *previous = sys.argv[1:]
    # commandline -ct can include the separator when the current token is empty.
    if current.isspace():
        current = ""
    try:
        parser = read_schema(path, directory, imports)
        if parser is None:
            return
        exclusive, matches = candidates(parser, previous, current)
        print("choices" if exclusive else "normal")
        seen = set()
        for value, description in matches:
            if not clean_text(value, 4096) or value in seen:
                continue
            print(f"{value}\t{description}" if clean_text(description, 160) else value)
            seen.add(value)
            if len(seen) == 256:
                break
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        # Incomplete edits and unsupported source fall back to Fish as usual.
        pass


if __name__ == "__main__":
    main()
