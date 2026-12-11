"""Match a batch of Pi-style edits and create its display diff and unified patch."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from itertools import accumulate
import re
from typing import NamedTuple
import unicodedata

LINE_ENDING = re.compile(r'\r\n?')
FUZZY_PUNCTUATION = str.maketrans({
    **dict.fromkeys('‘’‚‛', "'"), **dict.fromkeys('“”„‟', '"'),
    **dict.fromkeys('‐‑‒–—―−', '-'),
})
JS_SPACE = '\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff'


def lines(text):
    return re.findall(r'[^\n]*\n|[^\n]+', text)


def fuzzy(text):
    return '\n'.join(
        line.rstrip(JS_SPACE) for line in unicodedata.normalize('NFKC', text).split('\n')
    ).translate(FUZZY_PUNCTUATION)


def splice(text, replacements, start=0, end=None):
    pieces = []
    for left, right, value in replacements:
        pieces.extend((text[start:left], value))
        start = right
    pieces.append(text[start:end])
    return ''.join(pieces)


def preserve_unedited_lines(original, normalized, replacements):
    original_ends = [0, *accumulate(map(len, lines(original)))]
    normalized_ends = [0, *accumulate(map(len, lines(normalized)))]
    if len(original_ends) != len(normalized_ends):
        raise ValueError('Cannot preserve unchanged lines because the base content has a different line count.')
    groups = []
    for start, end, value in replacements:
        first = bisect_right(normalized_ends, start) - 1
        last = max(first + 1, bisect_left(normalized_ends, end))
        if first >= len(normalized_ends) - 1:
            raise ValueError('Replacement range is outside the base content.')
        if groups and first < groups[-1][1]:
            groups[-1][1] = max(last, groups[-1][1])
            groups[-1][2].append((start, end, value))
        else:
            groups.append([first, last, [(start, end, value)]])
    return [
        (original_ends[first], original_ends[last],
         splice(normalized, changes, normalized_ends[first], normalized_ends[last]))
        for first, last, changes in groups
    ]


def matching_replacements(base, edits, path):
    pairs = [(LINE_ENDING.sub('\n', item['oldText']), LINE_ENDING.sub('\n', item['newText']))
             for item in edits]
    for index, (old, _) in enumerate(pairs):
        if not old:
            label = 'oldText' if len(edits) == 1 else f'edits[{index}].oldText'
            raise ValueError(f'{label} must not be empty in {path}.')
    normalized = fuzzy(base)
    use_fuzzy = any(old not in base and fuzzy(old) in normalized for old, _ in pairs)
    search = normalized if use_fuzzy else base
    matches = []
    for index, (old, new) in enumerate(pairs):
        comparable = fuzzy(old)
        needle = old if old in search else comparable
        position = search.find(needle) if old in search or use_fuzzy else -1
        if position < 0:
            if len(edits) == 1:
                raise ValueError(f'Could not find the exact text in {path}. The old text must match exactly including all whitespace and newlines.')
            raise ValueError(f'Could not find edits[{index}] in {path}. The oldText must match exactly including all whitespace and newlines.')
        count = normalized.count(comparable) if comparable else max(0, len(normalized) - 1)
        if count > 1:
            label = 'the text' if len(edits) == 1 else f'edits[{index}]'
            unique = 'The text must be unique.' if len(edits) == 1 else 'Each oldText must be unique.'
            raise ValueError(f'Found {count} occurrences of {label} in {path}. {unique} Please provide more context to make it unique.')
        matches.append((position, position + len(needle), index, new))

    matches.sort(key=lambda match: match[0])
    for previous, current in zip(matches, matches[1:]):
        if previous[1] > current[0]:
            raise ValueError(f'edits[{previous[2]}] and edits[{current[2]}] overlap in {path}. Merge them into one edit or target disjoint regions.')
    replacements = [(start, end, value) for start, end, _, value in matches]
    return preserve_unedited_lines(base, normalized, replacements) if use_fuzzy else replacements


def use_original_line_endings(raw, replacements):
    crlf_positions = [match.start() - index for index, match in enumerate(re.finditer('\r\n', raw))]
    translated = []
    for start, end, value in replacements:
        start += bisect_left(crlf_positions, start)
        end += bisect_left(crlf_positions, end)
        lf = raw.find('\n', start)
        if lf < 0:
            lf = raw.rfind('\n', 0, start + 1)
        if lf < 0:
            ending = '\r' if '\r' in raw else '\n'
        else:
            ending = '\r\n' if lf > 0 and raw[lf - 1] == '\r' else '\n'
        translated.append((start, end, value.replace('\n', ending)))

    pieces = []
    cursor = 0
    for start, end, value in [*translated, (len(raw), len(raw), '')]:
        for piece in (raw[cursor:start], value):
            if piece:
                if pieces and pieces[-1].endswith('\r') and piece.startswith('\n'):
                    pieces.append('\n')
                pieces.append(piece)
        cursor = end
    return ''.join(pieces)


class Change(NamedTuple):
    tag: str
    count: int
    previous: Change | None


def append_change(previous, tag, count=1):
    if previous and previous.tag == tag:
        return Change(tag, previous.count + count, previous.previous)
    return Change(tag, count, previous)


def line_changes(before, after):
    """Find the shortest edit script using Myers's furthest-reaching diagonals."""
    old_length, new_length = len(before), len(after)

    def extend(old, diagonal, changes):
        start = old
        new = old - diagonal
        while old < old_length and new < new_length and before[old] == after[new]:
            old += 1
            new += 1
        if old > start:
            changes = append_change(changes, 'equal', old - start)
        return old, changes

    first = extend(0, 0, None)
    if first[0] == old_length == new_length:
        return first[1]
    if set(before).isdisjoint(after):
        changes = Change('delete', old_length, None) if old_length else None
        return append_change(changes, 'insert', new_length) if new_length else changes

    frontier = {0: first}
    lower = 1 if first[0] == new_length else -new_length
    upper = -1 if first[0] == old_length else old_length
    for distance in range(1, old_length + new_length + 1):
        next_frontier = {}
        first_diagonal = max(-distance, lower)
        first_diagonal += (first_diagonal + distance) % 2
        for diagonal in range(first_diagonal, min(distance, upper) + 1, 2):
            removal = frontier.get(diagonal - 1)
            addition = frontier.get(diagonal + 1)
            can_remove = removal is not None and removal[0] < old_length
            can_add = addition is not None and addition[0] - diagonal <= new_length
            if not can_remove and not can_add:
                continue
            if not can_remove or (can_add and removal[0] < addition[0]):
                old, previous = addition
                tag = 'insert'
            else:
                old, previous = removal
                old += 1
                tag = 'delete'
            old, changes = extend(old, diagonal, append_change(previous, tag))
            new = old - diagonal
            if old == old_length and new == new_length:
                return changes
            next_frontier[diagonal] = old, changes
            if old == old_length:
                upper = min(upper, diagonal - 1)
            if new == new_length:
                lower = max(lower, diagonal + 1)
        frontier = next_frontier
    raise ValueError('Could not calculate edit diff')


def diff_operations(before, after, old_offset, new_offset):
    changes = []
    current = line_changes(before, after)
    while current:
        changes.append(current)
        current = current.previous
    old, new = old_offset, new_offset
    for tag, count, _ in reversed(changes):
        old_end = old + (count if tag != 'insert' else 0)
        new_end = new + (count if tag != 'delete' else 0)
        yield tag, old, old_end, new, new_end
        old, new = old_end, new_end


def diff_windows(before, after, replacements):
    old_ends = [0, *accumulate(map(len, before))]
    new_ends = [0, *accumulate(map(len, after))]
    groups = []
    offset_delta = 0
    for start, stop, text in replacements:
        first = max(0, bisect_right(old_ends, start) - 1 - 32)
        touched_end = max(bisect_right(old_ends, start), bisect_left(old_ends, stop))
        last = min(len(before), touched_end + 32)
        new_start = bisect_left(new_ends, old_ends[first] + offset_delta)
        offset_delta += len(text) - (stop - start)
        new_end = bisect_left(new_ends, old_ends[last] + offset_delta)
        if groups and first <= groups[-1][1]:
            groups[-1][1] = max(last, groups[-1][1])
            groups[-1][3] = bisect_left(new_ends, old_ends[groups[-1][1]] + offset_delta)
        else:
            groups.append([first, last, new_start, new_end])
    return groups


def context_groups(operations):
    """Keep four unchanged lines on each side of a change."""
    context = 4
    group = []
    for tag, i, j, k, l in operations:
        if tag == 'equal' and not group:
            group = [(tag, max(i, j - context), j, max(k, l - context), l)]
        elif tag == 'equal' and j - i > 2 * context:
            yield [*group, (tag, i, i + context, k, k + context)]
            group = [(tag, j - context, j, l - context, l)]
        else:
            group.append((tag, i, j, k, l))
    if group and group[-1][0] == 'equal':
        tag, i, j, k, l = group[-1]
        group[-1] = (tag, i, min(j, i + context), k, min(l, k + context))
    if any(tag != 'equal' for tag, *_ in group):
        yield group


def render_diff(path, old, new, replacements):
    before, after = lines(old), lines(new)
    groups = (
        group
        for first, last, new_first, new_last in diff_windows(before, after, replacements)
        for group in context_groups(diff_operations(before[first:last], after[new_first:new_last], first, new_first))
    )
    width = len(str(max(old.count('\n'), new.count('\n')) + 1))
    patch = [f'--- {path}\n', f'+++ {path}\n']
    display = []
    first_changed = None

    def row(sign, number, line):
        return f'{sign}{number:>{width}} {line.removesuffix(chr(10))}'

    def patch_line(sign, line):
        patch.append(sign + line)
        if not line.endswith('\n'):
            patch.append('\n\\ No newline at end of file\n')

    end_of_previous = 0
    for group in groups:
        first_old, first_new = group[0][1], group[0][3]
        last_old, last_new = group[-1][2], group[-1][4]
        old_count, new_count = last_old - first_old, last_new - first_new
        patch.append(f'@@ -{first_old + bool(old_count)},{old_count} +{first_new + bool(new_count)},{new_count} @@\n')
        if first_old > end_of_previous:
            display.append(' ' * (width + 2) + '...')
        for tag, i, j, k, l in group:
            if tag == 'equal':
                for number in range(i, j):
                    line = before[number]
                    display.append(row(' ', number + 1, line))
                    patch_line(' ', line)
                continue
            if first_changed is None:
                first_changed = k + 1
            for sign, start, stop, source in (('-', i, j, before), ('+', k, l, after)):
                for number in range(start, stop):
                    line = source[number]
                    display.append(row(sign, number + 1, line))
                    patch_line(sign, line)
        end_of_previous = last_old
    if end_of_previous < len(before):
        display.append(' ' * (width + 2) + '...')
    return {'diff': '\n'.join(display), 'patch': ''.join(patch), 'firstChangedLine': first_changed}


def apply_edits(raw, edits, path):
    has_bom = raw.startswith('\ufeff')
    content = raw.removeprefix('\ufeff')
    base = LINE_ENDING.sub('\n', content)
    replacements = matching_replacements(base, edits, path)
    updated = splice(base, replacements)
    if updated == base:
        if len(edits) == 1:
            raise ValueError(f'No changes made to {path}. The replacement produced identical content. This might indicate an issue with special characters or the text not existing as expected.')
        raise ValueError(f'No changes made to {path}. The replacements produced identical content.')
    details = render_diff(path, base, updated, replacements)
    final = use_original_line_endings(content, replacements) if '\r' in content else updated
    return ('\ufeff' if has_bom else '') + final, details
