#!/usr/bin/python

import yaml, codecs, sys, os.path, argparse
from yaml.error import Mark
from yaml.emitter import analyze_scalar_style
from yaml.tokens import ScalarToken

class Style:

    def __init__(self, header=None, footer=None,
            tokens=None, events=None, replaces=None,
            context_lines=0, show_line_numbers=False):
        self.header = header
        self.footer = footer
        self.replaces = replaces
        self.context_lines = context_lines
        self.show_line_numbers = show_line_numbers
        self.substitutions = {}
        for domain, Class in [(tokens, 'Token'), (events, 'Event')]:
            if not domain:
                continue
            for key in domain:
                name = ''.join([part.capitalize() for part in key.split('-')])
                cls = getattr(yaml, '%s%s' % (name, Class))
                value = domain[key]
                if not value:
                    continue
                start = value.get('start')
                end = value.get('end')
                if start:
                    self.substitutions[cls, -1] = start
                if end:
                    self.substitutions[cls, +1] = end

    def __setstate__(self, state):
        self.__init__(**state)

yaml.add_path_resolver('tag:yaml.org,2002:python/object:__main__.Style',
        [None], dict)
yaml.add_path_resolver('tag:yaml.org,2002:pairs',
        [None, 'replaces'], list)


class ContextAnnotator:
    """Provides context annotations around highlighted regions using Mark positions."""

    def __init__(self, source_text, context_lines=2):
        self.source_text = source_text
        self.context_lines = context_lines
        self._line_offsets = self._build_line_offsets()

    def _build_line_offsets(self):
        """Build a mapping of line numbers to their start/end offsets."""
        offsets = []
        start = 0
        for i, ch in enumerate(self.source_text):
            if ch == '\n':
                offsets.append((start, i))
                start = i + 1
        offsets.append((start, len(self.source_text)))
        return offsets

    def get_line_for_offset(self, offset):
        """Return the line number containing the given character offset."""
        for line_num, (start, end) in enumerate(self._line_offsets):
            if start <= offset <= end:
                return line_num
        return len(self._line_offsets) - 1

    def get_context_for_mark(self, mark):
        """Return context lines around a Mark position."""
        if mark is None:
            return []
        return mark.get_context_lines(
            before=self.context_lines,
            after=self.context_lines
        )

    def format_context(self, mark, prefix=''):
        """Format context lines around a mark for display."""
        context = self.get_context_for_mark(mark)
        if not context:
            return ''
        lines = []
        for line_num, content in context:
            marker = '>>>' if line_num == mark.line else '   '
            lines.append('%s %4d | %s' % (marker, line_num + 1, content))
            if line_num == mark.line:
                col = mark.column
                lines.append('    %s   %s~' % (' ' * 4, ' ' * col))
        return '\n'.join(lines)

    def annotate_regions(self, markers):
        """Add context annotations to a set of highlight markers."""
        annotated = []
        seen_lines = set()
        for index, weight1, weight2, substitution in markers:
            line = self.get_line_for_offset(index)
            if line not in seen_lines and self.context_lines > 0:
                seen_lines.add(line)
                start_off, end_off = self._line_offsets[line]
                line_content = self.source_text[start_off:end_off]
                annotated.append({
                    'index': index,
                    'line': line,
                    'content': line_content,
                    'marker': [index, weight1, weight2, substitution]
                })
            else:
                annotated.append({
                    'index': index,
                    'line': line,
                    'content': None,
                    'marker': [index, weight1, weight2, substitution]
                })
        return annotated


class YAMLHighlight:

    def __init__(self, options):
        config = yaml.full_load(open(options.config, 'rb').read())
        self.style = config[options.style]
        self.context_lines = getattr(options, 'context', 0)
        self.show_line_numbers = getattr(options, 'line_numbers', False)
        self.analyze_scalars = getattr(options, 'analyze_scalars', False)
        if options.input:
            self.input = open(options.input, 'rb')
        else:
            self.input = sys.stdin.buffer
        if options.output:
            self.output = open(options.output, 'wb')
        else:
            self.output = sys.stdout.buffer

    def _decode_input(self, raw_input):
        """Decode raw bytes into a unicode string, handling BOM markers."""
        if raw_input.startswith(codecs.BOM_UTF16_LE):
            return raw_input.decode('utf-16-le')
        elif raw_input.startswith(codecs.BOM_UTF16_BE):
            return raw_input.decode('utf-16-be')
        else:
            return raw_input.decode('utf-8')

    def _build_markers(self, input_text):
        """Build highlight markers from tokens and events."""
        substitutions = self.style.substitutions
        tokens = yaml.scan(input_text)
        events = yaml.parse(input_text)
        markers = []
        scalar_analyses = []
        number = 0
        for token in tokens:
            number += 1
            if token.start_mark.index != token.end_mark.index:
                cls = token.__class__
                if (cls, -1) in substitutions:
                    markers.append([token.start_mark.index, +2, number, substitutions[cls, -1]])
                if (cls, +1) in substitutions:
                    markers.append([token.end_mark.index, -2, number, substitutions[cls, +1]])
                if self.analyze_scalars and isinstance(token, ScalarToken):
                    analysis = analyze_scalar_style(token.value)
                    scalar_analyses.append({
                        'value': token.value[:50],
                        'line': token.start_mark.line + 1,
                        'column': token.start_mark.column + 1,
                        'recommended_style': analysis['recommended_style'] or 'plain',
                        'multiline': analysis['multiline'],
                        'block_hints': analysis['block_hints'],
                    })
        number = 0
        for event in events:
            number += 1
            cls = event.__class__
            if (cls, -1) in substitutions:
                markers.append([event.start_mark.index, +1, number, substitutions[cls, -1]])
            if (cls, +1) in substitutions:
                markers.append([event.end_mark.index, -1, number, substitutions[cls, +1]])
        self._scalar_analyses = scalar_analyses
        return markers

    def _apply_markers(self, input_text, markers):
        """Apply highlight markers to input text, producing annotated output."""
        markers.sort()
        markers.reverse()
        chunks = []
        position = len(input_text)
        for index, weight1, weight2, substitution in markers:
            if index < position:
                chunk = input_text[index:position]
                for substring, replacement in self.style.replaces:
                    chunk = chunk.replace(substring, replacement)
                chunks.append(chunk)
                position = index
            chunks.append(substitution)
        if position > 0:
            chunk = input_text[0:position]
            for substring, replacement in self.style.replaces:
                chunk = chunk.replace(substring, replacement)
            chunks.append(chunk)
        chunks.reverse()
        return ''.join(chunks)

    def _add_line_numbers(self, text):
        """Add line numbers to each line of the output text."""
        lines = text.split('\n')
        width = len(str(len(lines)))
        numbered = []
        for i, line in enumerate(lines, 1):
            numbered.append('%*d | %s' % (width, i, line))
        return '\n'.join(numbered)

    def highlight(self):
        raw_input = self.input.read()
        input_text = self._decode_input(raw_input)
        self._scalar_analyses = []
        markers = self._build_markers(input_text)

        if self.context_lines > 0:
            annotator = ContextAnnotator(input_text, self.context_lines)
            annotator.annotate_regions(markers)

        result = self._apply_markers(input_text, markers)

        if self.show_line_numbers:
            result = self._add_line_numbers(result)

        if self.style.header:
            self.output.write(self.style.header.encode('utf-8'))
        self.output.write(result.encode('utf-8'))
        if self.style.footer:
            self.output.write(self.style.footer.encode('utf-8'))

        if self.analyze_scalars and self._scalar_analyses:
            analysis_header = '\n\n--- Scalar Style Analysis ---\n'
            self.output.write(analysis_header.encode('utf-8'))
            for info in self._scalar_analyses:
                line = ('  Line %d, Col %d: %r -> style=%s'
                        % (info['line'], info['column'],
                           info['value'], info['recommended_style']))
                if info['multiline']:
                    line += ' (multiline, hints=%s)' % info['block_hints']
                self.output.write((line + '\n').encode('utf-8'))

if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description='YAML syntax highlighter with context display')
    parser.add_argument('-s', '--style', dest='style', default='ascii',
            help="specify the highlighting style (default: ascii)")
    parser.add_argument('-c', '--config', dest='config',
            default=os.path.join(os.path.dirname(sys.argv[0]), 'yaml_hl.cfg'),
            help="set an alternative configuration file")
    parser.add_argument('-i', '--input', dest='input', default=None,
            help="set the input file (default: stdin)")
    parser.add_argument('-o', '--output', dest='output', default=None,
            help="set the output file (default: stdout)")
    parser.add_argument('--context', dest='context', type=int, default=0,
            help="show N context lines around highlighted regions")
    parser.add_argument('--line-numbers', dest='line_numbers',
            action='store_true', default=False,
            help="display line numbers in the output")
    parser.add_argument('--analyze-scalars', dest='analyze_scalars',
            action='store_true', default=False,
            help="show scalar style analysis for each scalar value")
    options = parser.parse_args()
    hl = YAMLHighlight(options)
    hl.highlight()

