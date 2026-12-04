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
from bang.builtin_specs import SPECS


def unicode_tables():
    if unicodedata.unidata_version != '15.0.0':
        raise SystemExit('Unicode table generation requires the pinned Unicode 15.0.0 data')
    properties = {'unicode_alpha':str.isalpha, 'unicode_alnum':str.isalnum,
                  'unicode_printable':str.isprintable, 'unicode_space':str.isspace}
    out = ['#pragma once', '#include <array>', '#include <cstddef>', '#include <cstdint>',
           '#include <utility>', 'namespace bang {',
           '// Unicode 15.0.0 generated from CPython character properties.']
    for name, predicate in properties.items():
        ranges, start = [], None
        for point in range(0x110001):
            member = point < 0x110000 and predicate(chr(point))
            if member and start is None:
                start = point
            elif not member and start is not None:
                ranges.append((start, point-1))
                start = None
        out.append('inline bool '+name+'(uint32_t cp) {')
        out.append('    static constexpr std::pair<uint32_t,uint32_t> ranges[] = {')
        for i in range(0,len(ranges),8):
            out.append('        '+', '.join('{%d,%d}' % r for r in ranges[i:i+8])+',')
        out += ['    };','    size_t lo = 0, hi = std::size(ranges);',
                '    while (lo < hi) {','        size_t mid = (lo + hi) / 2;',
                '        if (ranges[mid].second < cp) lo = mid + 1;',
                '        else hi = mid;','    }',
                '    return lo < std::size(ranges) && ranges[lo].first <= cp;', '}']
    return '\n'.join(out+['}'])+'\n'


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
            json.dumps({k:asdict(v) for k,v in SPECS.items()}, separators=(',',':')) +
            ')BANG";\n}\n'),
    }
    if args.unicode:
        tables['unicode.hpp'] = unicode_tables()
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
