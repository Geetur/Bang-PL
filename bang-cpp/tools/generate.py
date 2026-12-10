"""Verify or regenerate the VM opcode and builtin signature tables."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
import unicodedata

from opcodes import OPCODES

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root.parent))
from bang.builtin_specs import SPECS, STANDARD_BUILTINS


def range_function(name, predicate):
    ranges, start = [], None
    for point in range(0x110001):
        member = point < 0x110000 and predicate(chr(point))
        if member and start is None:
            start = point
        elif not member and start is not None:
            ranges.append((start, point - 1))
            start = None
    out = ['inline bool ' + name + '(uint32_t cp) {',
           '    static constexpr std::pair<uint32_t,uint32_t> ranges[] = {']
    for index in range(0, len(ranges), 8):
        out.append('        ' + ', '.join('{%d,%d}' % item for item in ranges[index:index + 8]) + ',')
    return out + ['    };', '    size_t lo = 0, hi = std::size(ranges);',
                  '    while (lo < hi) {', '        size_t mid = (lo + hi) / 2;',
                  '        if (ranges[mid].second < cp) lo = mid + 1;',
                  '        else hi = mid;', '    }',
                  '    return lo < std::size(ranges) && ranges[lo].first <= cp;', '}']


def unicode_tables():
    properties = {'unicode_alpha': str.isalpha, 'unicode_alnum': str.isalnum,
                  'unicode_printable': str.isprintable, 'unicode_space': str.isspace}
    out = ['#pragma once', '#include <array>', '#include <cstddef>', '#include <cstdint>',
           '#include <utility>', 'namespace bang {',
           '// Unicode 15.0.0 generated from CPython character properties.']
    for name, predicate in properties.items():
        out.extend(range_function(name, predicate))
    return '\n'.join(out + ['}']) + '\n'


def unicode_case_tables():
    out = ['#pragma once', '#include <algorithm>', '#include <array>', '#include <cstdint>',
           '#include <string_view>', '#include <utility>', 'namespace bang {',
           '// Unicode 15.0.0 case mappings generated from CPython.']
    for name, mapping in (('lower', str.lower), ('upper', str.upper)):
        pairs = []
        for point in range(128, 0x110000):
            char = chr(point)
            mapped = mapping(char)
            if mapped != char:
                value = ''.join(f'\\x{byte:02x}' for byte in mapped.encode('utf-8'))
                pairs.append(f'{{{point},"{value}"}}')
        out += [f'inline std::string_view unicode_{name}(uint32_t cp) {{',
                '    static constexpr std::pair<uint32_t,std::string_view> mappings[] = {']
        for index in range(0, len(pairs), 5):
            out.append('        ' + ', '.join(pairs[index:index + 5]) + ',')
        out += ['    };', '    auto it = std::lower_bound(std::begin(mappings), std::end(mappings), cp,',
                '        [](auto entry, uint32_t key) { return entry.first < key; });',
                '    return it != std::end(mappings) && it->first == cp ? it->second : std::string_view{};',
                '}']
    out.extend(range_function('unicode_cased', lambda char: char.isupper() or char.islower() or char.istitle()))
    # A case-ignorable character lets a cased letter on either side decide final sigma.
    out.extend(range_function('unicode_case_ignorable', lambda char:
        ('AΣ' + char).lower()[1] == 'ς' and ('AΣ' + char + 'A').lower()[1] == 'σ'))
    return '\n'.join(out + ['}']) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--unicode', action='store_true')
    args = parser.parse_args()
    tables = {
        'opcodes.hpp': ('#pragma once\n#include <cstdint>\nnamespace bang {\n'
                        'enum class Op: uint8_t {' + ','.join(OPCODES) + ',COUNT};\n'
                        'inline constexpr const char* opcode_names[]={' +
                        ','.join('"'+s+'"' for s in OPCODES) + '};\n}\n'),
        'builtin_specs.hpp': ('#pragma once\n#include <string_view>\nnamespace bang {\n'
            'inline constexpr std::string_view builtin_specs_json = R"BANG(' +
            json.dumps({name: {**asdict(spec), 'standard': name in STANDARD_BUILTINS}
                        for name, spec in SPECS.items()}, separators=(',',':')) +
            ')BANG";\n}\n'),
    }
    if args.unicode:
        if unicodedata.unidata_version != '15.0.0':
            raise SystemExit('Unicode table generation requires the pinned Unicode 15.0.0 data')
        tables['unicode.hpp'] = unicode_tables()
        tables['unicode_case.hpp'] = unicode_case_tables()
    for name, contents in tables.items():
        target = root/'generated'/name
        if args.check:
            if target.read_text() != contents:
                raise SystemExit(f'{target.name} is stale')
        elif not target.exists() or target.read_text() != contents:
            target.parent.mkdir(exist_ok=True)
            target.write_text(contents, encoding='utf-8', newline='\n')


if __name__ == '__main__':
    main()
