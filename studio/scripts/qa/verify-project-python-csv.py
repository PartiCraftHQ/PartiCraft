"""Independently inspect QA-generated CSV/statistics without executing its source."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path


ALIASES = {
    'count': {'count', 'n', 'sample_count', 'samples', '样本数', '数量'},
    'mean': {'mean', 'average', '均值', '平均值'},
    'std': {'std', 'population_std', 'std_population', 'standard_deviation', '总体标准差', '标准差'},
    'min': {'min', 'minimum', '最小值'},
    'max': {'max', 'maximum', '最大值'},
}


def stats_objects(value):
    if isinstance(value, dict):
        normalized = {}
        for key, item in value.items():
            for canonical, aliases in ALIASES.items():
                if str(key).strip().lower() in aliases and isinstance(item, (int, float)):
                    normalized[canonical] = item
        if set(normalized) == set(ALIASES):
            yield normalized
        for item in value.values():
            yield from stats_objects(item)
    elif isinstance(value, list):
        for item in value:
            yield from stats_objects(item)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--count', type=int, default=100000)
    args = parser.parse_args()
    directory = args.directory.resolve()
    csv_files = list(directory.glob('reports/**/*.csv')) + list(directory.glob('results/**/*.csv'))
    assert csv_files, 'The internal Agent did not create a CSV artifact.'
    matches = []
    for file in csv_files:
        with file.open(encoding='utf-8-sig', newline='') as stream:
            reader = csv.DictReader(stream)
            columns = reader.fieldnames or []
            rows = list(reader)
        if len(rows) != args.count or len(columns) < 2:
            continue
        value_column = next((column for column in columns if column.lower() in
                             {'value', 'sample', 'sample_value', 'x', '数值', '样本值'}), columns[-1])
        values = [float(row[value_column]) for row in rows]
        if not all(math.isfinite(value) for value in values):
            continue
        count = len(values)
        mean = math.fsum(values) / count
        std = math.sqrt(math.fsum((value - mean)**2 for value in values) / count)
        computed = dict(count=count, mean=mean, std=std, min=min(values), max=max(values))
        assert abs(mean) < .02 and .98 < std < 1.02
        assert computed['min'] < -3 and computed['max'] > 3
        assert len(set(values)) > .95 * count
        matches.append(dict(path=str(file), columns=columns, value_column=value_column,
                            bytes=file.stat().st_size,
                            sha256=hashlib.sha256(file.read_bytes()).hexdigest(), computed=computed))
    assert len(matches) == 1, 'Expected one unambiguous CSV with the requested sample count.'
    sample = matches[0]
    reported = []
    for file in directory.glob('reports/**/*.json'):
        try:
            payload = json.loads(file.read_text(encoding='utf-8-sig'))
        except (ValueError, OSError):
            continue
        for stats in stats_objects(payload):
            if stats['count'] != args.count:
                continue
            assert all(abs(stats[key] - sample['computed'][key]) <= 1e-6 * max(1, abs(sample['computed'][key]))
                       for key in ('mean', 'std', 'min', 'max')), 'Reported statistics disagree with actual CSV values.'
            reported.append(dict(path=str(file), values=stats))
    assert reported, 'No separately saved JSON statistics matching the actual CSV.'
    report = dict(passed=True, csv=sample, reported_statistics=reported,
                  note='Read existing artifacts only; population standard deviation independently recomputed.')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))


if __name__ == '__main__':
    main()
