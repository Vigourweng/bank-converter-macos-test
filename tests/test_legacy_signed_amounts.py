"""Fictional legacy statement regressions for explicit signed decimal amounts."""
import csv
from datetime import date
from decimal import Decimal
import os
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile
from xml.etree import ElementTree as ET


ROOT = Path(os.environ.get('BANK_TOOL_ROOT', Path(__file__).resolve().parents[1])).resolve()
sys.path.insert(0, str(ROOT))
import bank_merge as bank


S = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
OPENING = '+000000001000.00'
RECEIPT = '+000000000200.00'
PAYMENT = '-000000000050.00'
ZERO = '+000000000000.00'
CLOSING = '+000000001150.00'


def synthetic_rows(kind):
    """The three established legacy layouts share the same fictional activity."""
    if kind == 'seven-column':
        return [
            ['0', '1', 'BRANCH', '0', '', '', '0'],
            ['0', '000123', 'ACC-NO', '0', '', '', '0'],
            ['1', '20261101', 'OPEN', OPENING, '', '', '0'],
            ['1', '20261103', 'CREDIT', RECEIPT, 'SYNTHETIC RECEIPT', '', '+000000000000.00'],
            ['1', '20261104', 'DEBIT', PAYMENT, 'SYNTHETIC PAYMENT', '', '-000000000000.00'],
            ['1', '20261105', 'OTHER', ZERO, 'SYNTHETIC ZERO', '', '0.00'],
            ['1', '20261130', 'CLOSE', CLOSING, '', '', '0'],
        ]
    rows = [
        ['0', '1', 'BRANCH', '0', '', 'SYNTHETIC BRANCH', '0', '0'],
        ['0', '000123', 'ACC-NO', '0', '', '', '0', '0'],
    ]
    activity = [
        ['HIST', '20261103', '', RECEIPT, 'SYNTHETIC RECEIPT', '000001', '0', '0'],
        ['HIST', '20261104', '', PAYMENT, 'SYNTHETIC PAYMENT', '000002', '0', '0'],
        ['HIST', '20261105', '', ZERO, 'SYNTHETIC ZERO', '000003', '0', '0'],
    ]
    if kind == 'hist-balances':
        return rows + [
            ['HIST', '20261101', '', OPENING, '', 'STATEMENT OPENING BALANCE', '', '0'],
        ] + activity + [
            ['HIST', '20261130', '', CLOSING, '', 'STATEMENT CLOSING BALANCE', '', '0'],
        ]
    if kind == 'hist-metadata':
        return rows + [
            ['0', '0', 'OPEN', OPENING, 'SYNTHETIC OPENING', '', '0', '0'],
        ] + activity + [
            ['0', '0', 'CLOSE', CLOSING, 'SYNTHETIC CLOSING', '', '0', '0'],
        ]
    raise AssertionError('Unknown fictional fixture layout')


class LegacyMoneyTests(unittest.TestCase):
    def test_single_plus_and_zero_padding_are_exact_decimal_values(self):
        for raw, expected in ((OPENING, '1000.00'), (RECEIPT, '200.00'),
                              (CLOSING, '1150.00'), ('+000012.3', '12.30'),
                              ('+000012', '12.00')):
            with self.subTest(amount=raw):
                actual = bank.money(raw, 'SYNTHETIC AMOUNT')
                self.assertIsInstance(actual, Decimal)
                self.assertEqual(actual, Decimal(expected))
                self.assertEqual(format(actual, '.2f'), expected)

    def test_negative_and_unsigned_amounts_keep_existing_meaning(self):
        for raw, expected in ((PAYMENT, '-50.00'), ('-000012.3', '-12.30'),
                              ('000200.00', '200.00'), ('-12', '-12.00')):
            with self.subTest(amount=raw):
                self.assertEqual(bank.money(raw, 'SYNTHETIC AMOUNT'), Decimal(expected))

    def test_legitimate_zero_is_accepted_with_or_without_sign(self):
        for raw in (ZERO, '0', '000000.00', '+0', '-0.00'):
            with self.subTest(amount=raw):
                self.assertEqual(bank.money(raw, 'SYNTHETIC AMOUNT'), Decimal('0.00'))

    def test_grouping_and_multiple_signs_remain_rejected(self):
        for raw in ('+1,000.00', '1,000.00', '1,20', '++12.00', '+-12.00',
                    '-+12.00', '--12.00', '12.00+', '12.00-', '+', '-'):
            with self.subTest(amount=raw):
                with self.assertRaises(bank.InputError):
                    bank.money(raw, 'SYNTHETIC AMOUNT')

    def test_nonfinite_exponent_and_fractional_cent_forms_remain_rejected(self):
        for raw in ('NaN', '+NaN', 'Infinity', '+Infinity', '-Infinity',
                    '1e3', '+1E3', '-1e-2', '+12.001', '12.000', '-0.001', '.50', '12.'):
            with self.subTest(amount=raw):
                with self.assertRaises(bank.InputError):
                    bank.money(raw, 'SYNTHETIC AMOUNT')


class LegacySignedStatementTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='synthetic-legacy-signed-')
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)

    def write_source(self, kind, rows=None):
        source = self.folder / ('synthetic-' + kind + '.csv')
        with source.open('w', encoding='utf-8', newline='') as handle:
            csv.writer(handle).writerows(synthetic_rows(kind) if rows is None else rows)
        return source

    def test_plus_signed_opening_activity_closing_balance_in_each_legacy_layout(self):
        for kind in ('hist-metadata', 'seven-column', 'hist-balances'):
            with self.subTest(layout=kind):
                transactions, summary = bank.parse_source(self.write_source(kind), profiles=[])
                self.assertEqual([t.amount for t in transactions],
                                 [Decimal('200.00'), Decimal('-50.00'), Decimal('0.00')])
                self.assertEqual(summary['opening'], '1000.00')
                self.assertEqual(summary['closing'], '1150.00')
                self.assertEqual(summary['net'], '150.00')
                self.assertEqual(summary['balance_difference'], '0.00')
                self.assertEqual(summary['count'], 3)

    def test_explicit_plus_does_not_bypass_balance_validation(self):
        for kind in ('hist-metadata', 'seven-column', 'hist-balances'):
            with self.subTest(layout=kind):
                rows = synthetic_rows(kind)
                rows[-1][3] = '+000000001151.00'
                with self.assertRaisesRegex(bank.InputError, '余额|不平'):
                    bank.parse_source(self.write_source(kind, rows), profiles=[])

    def test_plus_signed_legacy_sources_export_matching_csv_and_formula_xlsx(self):
        for kind in ('hist-metadata', 'seven-column', 'hist-balances'):
            with self.subTest(layout=kind):
                source = self.write_source(kind)
                original = source.read_bytes()
                transactions, report = bank.prepare(files=[source], profiles=[])
                destination = bank.write_result(transactions, report, self.folder / 'generated')
                with (destination / 'ERP_import_2026-11.csv').open(encoding='utf-8-sig', newline='') as handle:
                    rows = list(csv.reader(handle))
                self.assertEqual(rows, bank.import_rows(transactions, '2026-11'))
                self.assertEqual(rows[0], bank.HEADER)
                self.assertEqual(rows[1], ['01/11/2026'] + [''] * 6)
                self.assertEqual(rows[-1], ['30/11/2026'] + [''] * 6)
                self.assertEqual([row[2] for row in rows[2:-1]], ['200.00', '-50.00', '0.00'])
                self.assertEqual(report['transaction_count'], 3)
                self.assertEqual(report['net'], '150.00')
                self.assertEqual(sum((Decimal(row[2]) for row in rows[2:-1]), Decimal('0')), Decimal('150.00'))
                self.check_xlsx(destination / 'ERP_import_2026-11.xlsx', rows)
                self.assertEqual(source.read_bytes(), original)

    def check_xlsx(self, path, expected):
        # Independent standard-library OOXML inspection: this does not use the
        # production writer or spreadsheet reader to validate its own output.
        with zipfile.ZipFile(path) as archive:
            self.assertIsNone(archive.testzip())
            sheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
            styles = ET.fromstring(archive.read('xl/styles.xml'))
        cells = {cell.get('r'): cell for cell in sheet.iter(f'{{{S}}}c')}
        formats = {item.get('numFmtId'): item.get('formatCode')
                   for item in styles.iter(f'{{{S}}}numFmt')}
        cell_styles = styles.find(f'{{{S}}}cellXfs')
        for index, row in enumerate(expected, 1):
            for column, text in zip('ABCDEFG', row):
                address = column + str(index)
                cell = cells.get(address)
                if text == '':
                    self.assertTrue(cell is None or not any((part.text or '') for part in cell.iter() if part is not cell), address)
                elif index == 1 or column not in ('A', 'C'):
                    self.assertEqual(cell.get('t'), 'inlineStr', address)
                    self.assertEqual(''.join(part.text or '' for part in cell.iter(f'{{{S}}}t')), text, address)
                    self.assertIsNone(cell.find(f'{{{S}}}f'), address)
                elif column == 'C':
                    self.assertNotIn(cell.get('t'), ('inlineStr', 's', 'str'))
                    self.assertIsNone(cell.find(f'{{{S}}}f'), address)
                    self.assertEqual(cell.findtext(f'{{{S}}}v'), text, address)
                    self.assertEqual(Decimal(cell.findtext(f'{{{S}}}v')), Decimal(text), address)
                else:
                    day, month, year = map(int, text.split('/'))
                    self.assertEqual(cell.findtext(f'{{{S}}}f'), f'DATE({year},{month},{day})', address)
                    serial = (date(year, month, day) - date(1899, 12, 31)).days + 1
                    self.assertEqual(int(cell.findtext(f'{{{S}}}v')), serial, address)
                    style = cell_styles[int(cell.get('s', '0'))]
                    self.assertEqual(formats[style.get('numFmtId')], 'dd/mm/yyyy')


if __name__ == '__main__':
    unittest.main(verbosity=2)
