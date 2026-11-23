# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["httpx==0.28.1", "certifi==2026.11.20"]
# ///
"""
Counts searchable Researchers@Brown person profiles and the organizations listed in their Brown affiliations.

You can run this script from any directory. These examples start at the repository root.
    uv run tools/count_profiles_and_affiliated_organizations.py
    uv run tools/count_profiles_and_affiliated_organizations.py --list

Reads public search totals, the organization directory, and VIVO's organization records.
Makes one GET at a time with a three-second pause before each request. Writes the report to stdout.
"""

import argparse
import re
import ssl
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

import certifi
import httpx

SITE = 'https://vivo.brown.edu'
INDIVIDUAL = 'http://vivo.brown.edu/individual/'
UNIVERSITY = INDIVIDUAL + 'org-brown-univ'
REQUEST_PAUSE = 3
PAGE_SIZE = 20  # The public search fixes this value.

CORE = 'http://vivoweb.org/ontology/core#'
BROWN = 'http://vivo.brown.edu/ontology/vivo-brown/'
DISPLAY = 'http://vivo.brown.edu/ontology/display#'
FOAF_ORGANIZATION = 'http://xmlns.com/foaf/0.1/Organization'
LABEL = 'http://www.w3.org/2000/01/rdf-schema#label'
SCHOOL_TYPES = {CORE + 'School', DISPLAY + 'Schools'}
DIVISION_TYPES = {CORE + 'Division'}
CATEGORY_TYPES = {
    'Schools': SCHOOL_TYPES,
    'Centers, programs, and institutes': {BROWN + 'InstituteCenterProgram', DISPLAY + 'CentersProgramsAndInstitutes'},
    'Departments (academic or clinical)': {
        CORE + 'Department',
        CORE + 'AcademicDepartment',
        BROWN + 'ClinicalDepartment',
        DISPLAY + 'Departments',
    },
    'Divisions': DIVISION_TYPES,
}


@dataclass
class Organization:
    """
    Collects the names, types, and immediate suborganizations VIVO publishes for one organization ID.
    """

    names: set[str] = field(default_factory=set)
    types: set[str] = field(default_factory=set)
    children: set[str] = field(default_factory=set)


def get_rows(client: httpx.Client, path: str, params: dict[str, str] | None = None) -> list[dict[str, object]]:
    """
    Reads one public JSON array and stops on a failed request or unexpected response.
    Called by: facet_counts(), organization_directory(), read_graph()
    """
    time.sleep(REQUEST_PAUSE)
    response = client.get(path, params=params)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
        raise ValueError(f'Expected a JSON list of records from {response.url}.')
    return data


def facet_counts(client: httpx.Client, name: str) -> dict[str, int]:
    """
    Reads every value of a search filter. For affiliations, limits the search to people.
    Called by: main()
    """
    params = {'f_name': name}
    if name == 'affiliations':
        params['fq'] = 'record_type|PEOPLE'
    counts: dict[str, int] = {}
    for row in get_rows(client, '/search_facets', params):
        label, count = row.get('text'), row.get('count')
        if not isinstance(label, str) or not label.strip() or label in counts or type(count) is not int or count < 0:
            raise ValueError(f'Invalid or repeated entry in the {name} search filter.')
        counts[label] = count
    return counts


def organization_directory(client: httpx.Client, total: int) -> dict[str, str]:
    """
    Reads the organization search pages and checks the number of distinct IDs against the directory total.
    Called by: main()
    """
    directory: dict[str, str] = {}
    for start in range(0, total, PAGE_SIZE):
        params = {'format': 'json', 'fq': 'record_type|ORGANIZATION', 'page': str(1 + start // PAGE_SIZE)}
        rows = get_rows(client, '/search', params)
        for row in rows:
            uri, name, short_id = row.get('id'), row.get('name'), row.get('vivo_id')
            if (
                not isinstance(short_id, str)
                or not re.fullmatch(r'[A-Za-z0-9_-]+', short_id)
                or not isinstance(uri, str)
                or uri != INDIVIDUAL + short_id
            ):
                raise ValueError('Invalid organization ID in the public directory.')
            if row.get('type') != 'ORGANIZATION' or not isinstance(name, str) or not name.strip() or uri in directory:
                raise ValueError('Invalid or repeated organization in the directory. Rerun for a fresh count.')
            directory[uri] = name
    if len(directory) != total:
        raise ValueError(
            f'The directory returned {len(directory)} distinct IDs, but the search counted {total}. Rerun later.'
        )
    return directory


def linked_values(node: dict[str, object], predicate: str, key: str) -> set[str]:
    """
    Reads text labels or linked IDs from an expanded JSON-LD property.
    Called by: read_graph()
    """
    entries = node.get(predicate, [])
    if not isinstance(entries, list):
        raise TypeError(f'Invalid JSON-LD list for {predicate}.')
    values: set[str] = set()
    for entry in entries:
        value = entry.get(key) if isinstance(entry, dict) else None
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f'Invalid JSON-LD value for {predicate}.')
        values.add(value)
    return values


def read_graph(client: httpx.Client, uri: str, organizations: dict[str, Organization]) -> None:
    """
    Reads one organization's JSON-LD export, which also describes many related organizations.
    Called by: classify_directory()
    """
    short_id = uri.removeprefix(INDIVIDUAL)
    rows = get_rows(client, f'/individual/{short_id}/{short_id}.jsonld')
    found = False
    for node in rows:
        types = node.get('@type', [])
        if not isinstance(types, list) or FOAF_ORGANIZATION not in types:
            continue
        identifier = node.get('@id')
        if not isinstance(identifier, str) or not all(isinstance(item, str) for item in types):
            raise ValueError(f'Invalid organization in the export for {short_id}.')
        record = organizations.setdefault(identifier, Organization())
        record.types.update(types)
        record.names.update(linked_values(node, LABEL, '@value'))
        record.children.update(linked_values(node, CORE + 'hasSubOrganization', '@id'))
        if identifier == uri:
            found = True
    if not found:
        raise ValueError(f'The export for {short_id} did not describe the requested organization.')


def classify_directory(client: httpx.Client, directory: dict[str, str]) -> dict[str, Organization]:
    """
    Reads the university, schools, and divisions first. Fetches individual records for any remaining directory IDs.
    Called by: main()
    """
    organizations: dict[str, Organization] = {}
    read_graph(client, UNIVERSITY, organizations)
    fetched = {UNIVERSITY}
    while True:
        known = directory.keys() & organizations.keys()
        branches = sorted(uri for uri in known - fetched if organizations[uri].types & (SCHOOL_TYPES | DIVISION_TYPES))
        missing = sorted(directory.keys() - organizations.keys())
        if not branches and not missing:
            break
        uri = (branches or missing)[0]
        read_graph(client, uri, organizations)
        fetched.add(uri)
    return organizations


def match_affiliations(
    affiliations: dict[str, int], directory: dict[str, str], organizations: dict[str, Organization]
) -> dict[str, set[str]]:
    """
    Matches positive-count affiliation names to directory IDs, including alternate labels in VIVO.
    Called by: main()
    """
    by_name: dict[str, set[str]] = defaultdict(set)
    for uri, name in directory.items():
        for label in organizations[uri].names | {name}:
            by_name[label].add(uri)
    covered: dict[str, set[str]] = defaultdict(set)
    unresolved: list[str] = []
    for label, count in affiliations.items():
        if count > 0:
            matches = by_name[label]
            if len(matches) == 1:
                covered[next(iter(matches))].add(label)
            else:
                unresolved.append(f'{label} ({len(matches)} matching directory IDs)')
    if unresolved:
        raise ValueError('Cannot confirm organization totals. Check these affiliations: ' + ', '.join(sorted(unresolved)))
    return covered


def print_coverage(
    covered: dict[str, set[str]], directory: dict[str, str], organizations: dict[str, Organization], list_units: bool
) -> None:
    """
    Prints counts by VIVO type and names the schools with direct affiliations or covered immediate suborganizations.
    Called by: main()
    """
    groups: dict[str, list[str]] = {label: [] for label in CATEGORY_TYPES}
    for uri in covered:
        categories = [label for label, types in CATEGORY_TYPES.items() if organizations[uri].types & types]
        group = ' / '.join(categories) if categories else 'Other organization types'
        groups.setdefault(group, []).append(uri)
    print(f'Distinct organizations those names refer to: {len(covered):,} (each counts once, even if it has multiple names)')
    for group, members in groups.items():
        if list_units:
            print()
        print(f'  {group}: {len(members):,}')
        if list_units:
            for uri in sorted(members, key=directory.__getitem__):
                aliases = sorted(covered[uri] - {directory[uri]})
                note = f' (also listed as {", ".join(aliases)})' if aliases else ''
                print(f'    {directory[uri]}{note}')
    print()
    print(
        'VIVO groups centers, programs, and institutes together. Separate center and institute totals are unavailable here.'
    )
    schools = sorted(
        name
        for uri, name in directory.items()
        if organizations[uri].types & SCHOOL_TYPES and (uri in covered or organizations[uri].children & covered.keys())
    )
    print()
    print(f'Schools with a direct affiliation or an affiliated immediate suborganization: {len(schools)}')
    for school in schools:
        print(f'  {school}')


def main() -> None:
    """
    Reads the public totals and prints the dated report.
    Called by: the script entry point
    """
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--list', action='store_true', help='List the directly covered organizations under each VIVO type.')
    args = parser.parse_args()
    try:
        with httpx.Client(base_url=SITE, verify=ssl.create_default_context(cafile=certifi.where()), timeout=30) as client:
            totals = facet_counts(client, 'record_type')
            if 'PEOPLE' not in totals or 'ORGANIZATION' not in totals:
                raise ValueError('The public search did not return both people and organization totals.')
            print(f'Researchers@Brown | {datetime.now().astimezone():%Y-%m-%d %H:%M %Z} | {SITE}')
            print()
            print(f'Searchable person profiles: {totals["PEOPLE"]:,}')
            print(f'Organization records in Researchers@Brown public search: {totals["ORGANIZATION"]:,}')
            affiliations = facet_counts(client, 'affiliations')
            print()
            print(f'Distinct Brown affiliation names used on person profiles: {sum(n > 0 for n in affiliations.values()):,}')
            directory = organization_directory(client, totals['ORGANIZATION'])
            organizations = classify_directory(client, directory)
            covered = match_affiliations(affiliations, directory, organizations)
            print_coverage(covered, directory, organizations, args.list)
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        sys.exit(f'Report incomplete. {exc}')


if __name__ == '__main__':
    main()
