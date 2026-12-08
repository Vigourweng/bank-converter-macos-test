"""Fictional end-to-end regressions for selecting a month from full statements."""
import csv
from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import zipfile
from xml.etree import ElementTree as ET


ROOT = Path(os.environ.get('BANK_TOOL_ROOT', Path(__file__).resolve().parents[1])).resolve()
sys.path.insert(0, str(ROOT))
import bank_merge as bank


S = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
BOUNDARY_ACTIVITY = [
    ('2026-10-31T23:59:59', '10.00', 'SYNTHETIC OCTOBER', 'OCT-END'),
    ('2026-11-01T00:00:00', '200.00', 'SYNTHETIC NOVEMBER FIRST', 'NOV-FIRST'),
    ('2026-11-01T00:00:01', '-30.00', 'SYNTHETIC NOVEMBER AFTER MIDNIGHT', 'NOV-AFTER'),
    ('2026-11-30T23:59:58', '40.00', 'SYNTHETIC NOVEMBER BEFORE END', 'NOV-BEFORE'),
    ('2026-11-30T23:59:59', '-20.00', 'SYNTHETIC NOVEMBER LAST', 'NOV-LAST'),
    ('2026-12-01T00:00:00', '7.00', 'SYNTHETIC DECEMBER', 'DEC-FIRST'),
]


class MonthFilterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='fictional-month-filter-')
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)

    def source(self, activity=BOUNDARY_ACTIVITY, *, name='Synthetic mixed statement.csv',
               account='000123', opening='1000.00', closing=None):
        path = self.folder / name
        running = Decimal(opening)
        rows = [['Date', 'Description', 'Amount', 'Balance', 'Account Number', 'Reference'],
                ['', 'Opening balance', '', format(running, '.2f'), account, '']]
        for stamp, amount, description, reference in activity:
            running += Decimal(amount)
            rows.append([stamp, description, amount, format(running, '.2f'), account, reference])
        rows.append(['', 'Closing balance', '', format(running, '.2f') if closing is None else closing, account, ''])
        self.write_csv(path, rows)
        return path

    def write_csv(self, path, rows):
        with path.open('w', encoding='utf-8', newline='') as handle:
            csv.writer(handle).writerows(rows)

    def read_csv(self, path):
        with path.open(encoding='utf-8-sig', newline='') as handle:
            return list(csv.reader(handle))

    def prepare(self, source, period='2026-11', reference=None):
        return bank.prepare(period=period, reference=reference, files=[source], profiles=[])

    def test_explicit_month_is_inclusive_and_preserves_original_transaction_order(self):
        source = self.source()
        original = source.read_bytes()
        transactions, report = self.prepare(source)
        self.assertEqual([t.reference for t in transactions],
                         ['NOV-FIRST', 'NOV-AFTER', 'NOV-BEFORE', 'NOV-LAST'])
        self.assertEqual([t.date.strftime('%Y-%m-%d') for t in transactions],
                         ['2026-11-01', '2026-11-01', '2026-11-30', '2026-11-30'])
        self.assertEqual([t.source_row for t in transactions], [4, 5, 6, 7])
        self.assertEqual(report['transaction_count'], 4)
        self.assertEqual(report['total_in'], '240.00')
        self.assertEqual(report['total_out'], '50.00')
        self.assertEqual(report['net'], '190.00')
        self.assertEqual(report['month_filter'], {
            'applied': True, 'period': '2026-11',
            'source_months': ['2026-10', '2026-11', '2026-12'],
            'input_count': 6, 'included_count': 4, 'excluded_count': 2,
            'excluded_by_month': {'2026-10': 1, '2026-12': 1},
        })
        self.assertEqual(source.read_bytes(), original)

    def test_source_summary_keeps_full_statement_balances_and_separate_selected_totals(self):
        _, report = self.prepare(self.source())
        summary = report['sources'][0]
        self.assertEqual(summary['count'], 6)
        self.assertEqual(summary['opening'], '1000.00')
        self.assertEqual(summary['net'], '207.00')
        self.assertEqual(summary['closing'], '1207.00')
        self.assertEqual(summary['balance_difference'], '0.00')
        self.assertEqual(summary['selected_count'], 4)
        self.assertEqual(summary['selected_net'], '190.00')
        self.assertEqual(summary['excluded_count'], 2)

    def test_filter_does_not_sort_selected_transactions_into_a_new_date_order(self):
        activity = [BOUNDARY_ACTIVITY[0], BOUNDARY_ACTIVITY[4],
                    BOUNDARY_ACTIVITY[1], BOUNDARY_ACTIVITY[-1]]
        transactions, report = self.prepare(self.source(activity))
        self.assertEqual([t.reference for t in transactions], ['NOV-LAST', 'NOV-FIRST'])
        self.assertEqual([t.source_row for t in transactions], [4, 5])
        self.assertEqual(report['transaction_count'], 2)
        self.assertEqual(report['net'], '180.00')

    def test_reference_comparison_uses_only_selected_month(self):
        source = self.source()
        reference = self.folder / 'Synthetic November IQ reference.csv'
        rows = [bank.HEADER, ['01/11/2026'] + [''] * 6]
        for stamp, amount, description, number in BOUNDARY_ACTIVITY[1:-1]:
            day = date.fromisoformat(stamp[:10]).strftime('%d/%m/%Y')
            rows.append([day, '', amount, description, number, '', ''])
        rows.append(['30/11/2026'] + [''] * 6)
        self.write_csv(reference, rows)
        _, report = self.prepare(source, reference=reference)
        comparison = report['reference_comparison']
        self.assertEqual(comparison['transaction_count'], 4)
        self.assertTrue(comparison['same_transactions'])
        self.assertTrue(comparison['same_dates_and_amounts'])
        self.assertTrue(comparison['same_order'])
        self.assertEqual(comparison['missing_in_generated'], 0)
        self.assertEqual(comparison['extra_in_generated'], 0)

    def test_duplicate_warning_ignores_excluded_months(self):
        activity = [
            ('2026-10-31', '5.00', 'SYNTHETIC DUPLICATE', 'OUTSIDE'),
            ('2026-10-31', '5.00', 'SYNTHETIC DUPLICATE', 'OUTSIDE'),
            ('2026-11-05', '20.00', 'SYNTHETIC NOVEMBER', 'INCLUDED'),
            ('2026-12-01', '-2.00', 'SYNTHETIC DUPLICATE', 'OUTSIDE-DEC'),
            ('2026-12-01', '-2.00', 'SYNTHETIC DUPLICATE', 'OUTSIDE-DEC'),
        ]
        transactions, report = self.prepare(self.source(activity))
        self.assertEqual(len(transactions), 1)
        self.assertEqual(report['net'], '20.00')
        self.assertFalse(any('组日期、金额、说明、参考号完全相同' in item for item in report['warnings']))

    def test_selected_duplicates_are_retained_and_only_their_group_is_reported(self):
        activity = [
            ('2026-10-31', '5.00', 'SYNTHETIC DUPLICATE', 'OUTSIDE'),
            ('2026-10-31', '5.00', 'SYNTHETIC DUPLICATE', 'OUTSIDE'),
            ('2026-11-05', '20.00', 'SYNTHETIC NOVEMBER DUPLICATE', 'INCLUDED'),
            ('2026-11-05', '20.00', 'SYNTHETIC NOVEMBER DUPLICATE', 'INCLUDED'),
        ]
        transactions, report = self.prepare(self.source(activity))
        self.assertEqual(len(transactions), 2)
        self.assertEqual(report['net'], '40.00')
        warning = [item for item in report['warnings'] if '组日期、金额、说明、参考号完全相同' in item]
        self.assertEqual(len(warning), 1)
        self.assertTrue(warning[0].startswith('1 组'), warning)

    def test_blank_month_on_mixed_source_requests_an_explicit_month(self):
        with self.assertRaises(bank.InputError) as caught:
            self.prepare(self.source(), period='')
        self.assertIn('月份', str(caught.exception))
        self.assertTrue(any(word in str(caught.exception) for word in ('填写', '选择', '指定')))

    def test_target_month_without_any_transactions_is_rejected(self):
        with self.assertRaises(bank.InputError) as caught:
            self.prepare(self.source(), period='2027-01')
        self.assertIn('2027-01', str(caught.exception))
        self.assertTrue(any(word in str(caught.exception) for word in ('没有', '无', '不含')))

    def test_wrong_full_source_closing_balance_is_rejected_before_month_selection(self):
        with self.assertRaisesRegex(bank.InputError, '余额|不平|期初'):
            self.prepare(self.source(closing='1208.00'))

    def test_invalid_excluded_transaction_cannot_be_hidden_by_filtering(self):
        source = self.source()
        rows = self.read_csv(source)
        rows[2][2] = '99.00'  # Corrupt only October; November rows are unchanged.
        self.write_csv(source, rows)
        with self.assertRaisesRegex(bank.InputError, '余额|不平|期初'):
            self.prepare(source)

    def test_multiple_sources_allow_an_account_with_no_target_month_rows(self):
        outside = self.source([
            ('2026-10-31', '10.00', 'SYNTHETIC OUTSIDE OCT', 'OUT-OCT'),
            ('2026-12-01', '20.00', 'SYNTHETIC OUTSIDE DEC', 'OUT-DEC'),
        ], name='A fictional outside account.csv', account='000456', opening='100.00')
        inside = self.source([
            ('2026-11-15', '25.00', 'SYNTHETIC INCLUDED ACCOUNT', 'IN-NOV'),
        ], name='B fictional included account.csv', account='000789', opening='500.00')
        original = {path: path.read_bytes() for path in (outside, inside)}
        transactions, report = bank.prepare(period='2026-11', files=[inside, outside], profiles=[])
        self.assertEqual([t.reference for t in transactions], ['IN-NOV'])
        self.assertEqual(report['source_count'], 2)
        self.assertEqual(report['transaction_count'], 1)
        self.assertEqual(report['net'], '25.00')
        self.assertEqual(report['month_filter']['input_count'], 3)
        self.assertEqual(report['month_filter']['included_count'], 1)
        self.assertEqual(report['month_filter']['excluded_count'], 2)
        summaries = {item['file']: item for item in report['sources']}
        self.assertEqual(summaries[outside.name]['count'], 2)
        self.assertEqual(summaries[outside.name]['selected_count'], 0)
        self.assertEqual(summaries[outside.name]['selected_net'], '0.00')
        self.assertEqual(summaries[outside.name]['excluded_count'], 2)
        self.assertEqual(summaries[outside.name]['opening'], '100.00')
        self.assertEqual(summaries[outside.name]['closing'], '130.00')
        self.assertEqual(summaries[inside.name]['selected_count'], 1)
        self.assertEqual({path: path.read_bytes() for path in original}, original)

    def test_single_month_automatic_behavior_keeps_all_original_transactions(self):
        source = self.source(BOUNDARY_ACTIVITY[1:-1])
        transactions, report = self.prepare(source, period='')
        self.assertEqual(report['period'], '2026-11')
        self.assertEqual([t.reference for t in transactions], ['NOV-FIRST', 'NOV-AFTER', 'NOV-BEFORE', 'NOV-LAST'])
        self.assertEqual(report['net'], '190.00')
        self.assertEqual(report['sources'][0]['opening'], '1000.00')
        self.assertEqual(report['sources'][0]['closing'], '1190.00')
        self.assertFalse(report['month_filter']['applied'])
        self.assertEqual(report['month_filter']['excluded_count'], 0)
        self.assertEqual(report['month_filter']['excluded_by_month'], {})
        output = bank.write_result(transactions, report, self.folder / 'generated')
        self.assertFalse((output / '月份筛选排除.csv').exists())

    def test_exports_boundaries_trace_and_exclusions_without_changing_inputs(self):
        source = self.source()
        original = source.read_bytes()
        transactions, report = self.prepare(source)
        self.assertEqual(report['excluded_transactions'], [
            {'source': source.name, 'source_row': 3, 'account': '000123', 'date': '2026-10-31',
             'amount': '10.00', 'description': 'SYNTHETIC OCTOBER', 'reference': 'OCT-END'},
            {'source': source.name, 'source_row': 8, 'account': '000123', 'date': '2026-12-01',
             'amount': '7.00', 'description': 'SYNTHETIC DECEMBER', 'reference': 'DEC-FIRST'},
        ])
        output = bank.write_result(transactions, report, self.folder / 'generated')
        rows = self.read_csv(output / 'ERP_import_2026-11.csv')
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[0], bank.HEADER)
        self.assertEqual(rows[1], ['01/11/2026'] + [''] * 6)
        self.assertEqual(rows[-1], ['30/11/2026'] + [''] * 6)
        self.assertEqual([row[4] for row in rows[2:-1]], ['NOV-FIRST', 'NOV-AFTER', 'NOV-BEFORE', 'NOV-LAST'])
        self.assertEqual([row[2] for row in rows[2:-1]], ['200.00', '-30.00', '40.00', '-20.00'])
        self.check_xlsx(output / 'ERP_import_2026-11.xlsx', rows)
        trace = self.read_csv(output / '来源追踪.csv')
        self.assertEqual(len(trace), 5)
        self.assertEqual([row[0] for row in trace[1:]], ['3', '4', '5', '6'])
        self.assertEqual([row[2] for row in trace[1:]], ['4', '5', '6', '7'])
        self.assertEqual([row[4] for row in trace[1:]], ['2026-11-01', '2026-11-01', '2026-11-30', '2026-11-30'])
        detail_path = output / '月份筛选排除.csv'
        self.assertTrue(detail_path.read_bytes().startswith(b'\xef\xbb\xbf'))
        detail = self.read_csv(detail_path)
        self.assertEqual(detail[0], ['来源文件', '原始行号', '账户编号', '日期', '金额', '说明', '参考号'])
        self.assertEqual(detail[1:], [
            [source.name, '3', '000123', '2026-10-31', '10.00', 'SYNTHETIC OCTOBER', 'OCT-END'],
            [source.name, '8', '000123', '2026-12-01', '7.00', 'SYNTHETIC DECEMBER', 'DEC-FIRST'],
        ])
        saved = json.loads((output / '校验数据.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['month_filter'], report['month_filter'])
        self.assertEqual(saved['generated_files']['excluded_transactions'], detail_path.name)
        self.assertEqual(saved['transaction_count'], 4)
        self.assertEqual(source.read_bytes(), original)

    def test_exclusion_detail_is_recognized_as_a_report_even_if_renamed(self):
        source = self.source()
        transactions, report = self.prepare(source)
        output = bank.write_result(transactions, report, self.folder / 'generated')
        copied = self.folder / 'A renamed fictional report.csv'
        shutil.copyfile(output / '月份筛选排除.csv', copied)
        paths, skipped = bank.choose_sources(self.folder)
        self.assertEqual(paths, [source.resolve()])
        self.assertIn(copied.name, skipped)

    def check_xlsx(self, path, expected):
        with zipfile.ZipFile(path) as archive:
            self.assertIsNone(archive.testzip())
            sheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
        cells = {cell.get('r'): cell for cell in sheet.iter(f'{{{S}}}c')}
        self.assertEqual(len(sheet.findall(f'{{{S}}}sheetData/{{{S}}}row')), len(expected))
        for row_number, row in enumerate(expected[1:], 2):
            day, month, year = map(int, row[0].split('/'))
            cell = cells[f'A{row_number}']
            self.assertEqual(cell.findtext(f'{{{S}}}f'), f'DATE({year},{month},{day})')
            serial = (date(year, month, day) - date(1899, 12, 31)).days + 1
            self.assertEqual(int(cell.findtext(f'{{{S}}}v')), serial)
            for column, text in zip('BCDEFG', row[1:]):
                cell = cells.get(column + str(row_number))
                if text == '':
                    self.assertTrue(cell is None or not any((part.text or '') for part in cell.iter() if part is not cell))
                elif column == 'C':
                    self.assertEqual(Decimal(cell.findtext(f'{{{S}}}v')), Decimal(text))
                else:
                    self.assertEqual(''.join(part.text or '' for part in cell.iter(f'{{{S}}}t')), text)


if __name__ == '__main__':
    unittest.main(verbosity=2)
