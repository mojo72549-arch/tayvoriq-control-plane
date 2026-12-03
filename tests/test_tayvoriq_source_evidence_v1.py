import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from tayvoriq_source_evidence_v1 import validate_pair, source_support, _numbers
from tayvoriq_agent_hf_v2 import corroborated_headline


class SourceEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.candidate = {"title": "Mercedes investiert in Stuttgart in Werk"}
        self.records = [
            {"title": "Mercedes investiert in Stuttgart in Werk", "context": "Mercedes plant Investitionen in das Werk in Stuttgart.", "url": "https://tagesschau.de/wirtschaft/werk"},
            {"title": "Werk Stuttgart: Mercedes investiert", "context": "Das Werk Stuttgart bekommt Investitionen von Mercedes.", "url": "https://dw.com/werk"},
        ]

    def test_same_story_is_accepted_and_support_is_derived_from_original(self):
        self.assertEqual(validate_pair(self.candidate, self.records), [])
        text, digest = source_support(self.records[0])
        self.assertEqual(text, self.records[0]["title"] + " " + self.records[0]["context"])
        self.assertEqual(len(digest), 64)

    def test_mercedes_and_hamburg_flood_cannot_confirm_each_other(self):
        self.records[1].update(title="Hochwasser in Hamburg erwartet", context="Elbe steigt nach starkem Regen an.")
        reasons = validate_pair(self.candidate, self.records)
        self.assertIn("source_records_do_not_establish_same_story", reasons)
        self.assertIn("source_2_does_not_support_headline", reasons)

    def test_same_entity_alone_does_not_prove_same_event(self):
        self.records[1].update(title="Mercedes gewinnt Rennen in Monaco", context="Mercedes gewinnt mit neuem Fahrer.")
        self.assertTrue(validate_pair(self.candidate, self.records))

    def test_shared_company_and_location_cannot_hide_different_action(self):
        self.records[1].update(title="Mercedes schließt Werk in Stuttgart", context="Mercedes schließt das Werk in Stuttgart.")
        self.assertIn("source_2_does_not_support_headline", validate_pair(self.candidate, self.records))

    def test_generic_shared_nouns_cannot_hide_investment_versus_closure(self):
        self.candidate["title"] = "Mercedes Werk Stuttgart"
        self.records[1].update(title="Mercedes schließt Werk Stuttgart", context="Mercedes schließt das Werk in Stuttgart.")
        self.assertIn("shared_headline_event_anchor_required", validate_pair(self.candidate, self.records))

    def test_proposal_or_denial_cannot_be_relabelled_as_confirmed_event(self):
        for title in ("Mercedes plant Investitionen in Werk Stuttgart", "Mercedes investiert nicht in Werk Stuttgart"):
            self.records[1]["title"] = title
            self.assertIn("headline_event_status_not_correlated", validate_pair(self.candidate, self.records))

    def test_inflected_proposal_or_denial_markers_remain_tentative(self):
        self.candidate["title"] = "Mercedes und Bosch investieren in Stuttgart"
        for marker in ("planen", "planten", "beabsichtigen", "erwägen"):
            for record in self.records:
                record["title"] = f"Mercedes und Bosch {marker} in Stuttgart zu investieren"
                record["context"] = record["title"]
            self.assertIn("headline_event_status_not_correlated", validate_pair(self.candidate, self.records), marker)
        for record in self.records:
            record["title"] = "Mercedes und Bosch dementieren Investitionen in Stuttgart"
            record["context"] = record["title"]
        self.assertIn("headline_event_status_not_correlated", validate_pair(self.candidate, self.records))

    def test_invented_headline_number_is_rejected(self):
        self.candidate["title"] = "Mercedes investiert 1000 Millionen in Stuttgart Werk"
        self.assertIn("source_1_missing_headline_number", validate_pair(self.candidate, self.records))

    def test_ai_usage_survey_keeps_the_percentage_and_original_population(self):
        title = '42 % der 16- bis 74-Jährigen in Deutschland nutzen 2026 generative KI-Tools'
        official = {'url': 'https://www.destatis.de/presse/ki', 'title': title,
                    'context': 'Die Befragten nutzten KI innerhalb der letzten drei Monate.'}
        report = {'url': 'https://www.zdfheute.de/video/ki',
                  'title': '42 Prozent der Deutschen nutzen generative KI',
                  'context': 'In Deutschland waren es 2026 42 Prozent der 16- bis 74-Jährigen.'}
        self.assertEqual(corroborated_headline(official, report), title)

        other_share = {**report, 'title': report['title'].replace('42', '32')}
        self.assertIn('usage_share_not_independently_confirmed', validate_pair({'title': title}, [official, other_share]))
        self.assertEqual(corroborated_headline(official, other_share), '')
        other_population = {**report, 'context': report['context'].replace('74', '64')}
        self.assertEqual(corroborated_headline(official, other_population), '')

    def test_real_wage_headline_keeps_direction_quarter_and_numerical_support(self):
        official = {"url": "https://www.destatis.de/presse/loehne",
                    "title": "Reallöhne im 3. Quartal 2026 um 1,3 % höher als im Vorjahresquartal",
                    "context": "Die Nominallöhne stiegen um 4,3 Prozent."}
        editorial = {"url": "https://www.n-tv.de/wirtschaft/realloehne",
                     "title": "Trotz erhöhter Inflation: Reallöhne steigen im dritten Quartal",
                     "context": "Die Energiepreise bleiben hoch. Die Löhne sind um 4,3 Prozent gestiegen."}
        headline = "Reallöhne steigen im dritten Quartal"

        self.assertEqual(corroborated_headline(official, editorial), headline)
        self.assertEqual(validate_pair({"title": headline}, [official, editorial]), [])
        self.assertIn("source_2_missing_headline_number", validate_pair({
            "title": "Reallöhne steigen im dritten Quartal um 1,3 Prozent",
        }, [official, editorial]))
        for wrong in ("Reallöhne steigen im vierten Quartal",
                      "Reallöhne sinken im dritten Quartal, Preise steigen",
                      "Nominallöhne steigen im dritten Quartal"):
            other = {**editorial, "title": wrong}
            self.assertEqual(corroborated_headline(official, other), "", wrong)

    def test_decimal_numbers_cannot_become_ten_times_larger(self):
        for decimal in ('1.5', '1,5'):
            self.assertNotEqual(_numbers(decimal), _numbers('15'))
            self.candidate['title'] = 'Mercedes investiert 15 Millionen in Werk Stuttgart'
            for record in self.records:
                record['context'] = f'Mercedes investiert {decimal} Millionen in Werk Stuttgart.'
            self.assertIn('source_1_missing_headline_number', validate_pair(self.candidate, self.records))
        self.assertEqual(_numbers('1.5'), _numbers('1,5'))
        self.assertEqual(_numbers('1.000,50'), _numbers('1,000.50'))
        self.assertEqual(_numbers('1.000.000'), _numbers('1000000'))
        self.assertNotEqual(_numbers('1.000'), _numbers('1000'))
        self.assertNotEqual(_numbers('-5'), _numbers('5'))

    def test_reform_draft_uses_both_publishers_without_upgrading_its_status(self):
        short = {"url": "https://www.swr.de/bericht", "title": "Schweitzer legt Entwurf für Rentenreform vor",
                 "context": "Der Arbeitsminister hat im Bundestag über die Reform gesprochen."}
        full = {"url": "https://www.spiegel.de/politik/bericht",
                "title": "Rente: Arbeitsminister Alexander Schweitzer legt Gesetzentwurf zur Rentenreform vor",
                "context": "Der Entwurf befindet sich in der internen Abstimmung."}

        self.assertEqual(corroborated_headline(short, full), short['title'])
        for wrong in ("Schweitzer will Entwurf für Rentenreform vorlegen",
                      "Schweitzer legt Gesetzentwurf zur Steuerreform vor",
                      "Schweitzer beschließt Rentenreform",
                      "Klingbeil legt Gesetzentwurf zur Rentenreform vor"):
            other = {**full, 'title': wrong, 'context': ''}
            self.assertEqual(corroborated_headline(short, other), '', wrong)

    def test_generic_announcements_are_not_shared_substantive_event_anchors(self):
        self.candidate['title'] = 'Mercedes kündigt Änderung in Stuttgart an'
        self.records[0]['title'] = 'Mercedes kündigt Investitionen in Stuttgart an'
        self.records[1]['title'] = 'Mercedes kündigt Schließung in Stuttgart an'
        self.assertIn('shared_headline_event_anchor_required', validate_pair(self.candidate, self.records))

    def test_bbc_aliases_and_declared_syndication_are_not_independent(self):
        self.records[0]["url"] = "https://bbc.com/news/1"
        self.records[1]["url"] = "https://feeds.bbc.co.uk/news/2"
        self.assertTrue(validate_pair(self.candidate, self.records))
        self.records[0]["url"] = "https://tagesschau.de/1"
        self.records[1]["url"] = "https://dw.com/2"
        for record in self.records:
            record["wire_agency"] = "Reuters"
        self.assertIn("same_declared_reporting_origin", validate_pair(self.candidate, self.records))

    def test_identical_long_context_is_not_independent_confirmation(self):
        for record in self.records:
            record["context"] = "Mercedes investiert in Stuttgart in sein Werk. " * 4
        self.assertIn("identical_source_context_is_not_independent_confirmation", validate_pair(self.candidate, self.records))


if __name__ == "__main__":
    unittest.main()


def test_swr_and_tagesschau_mirror_are_the_same_reporting_source():
    records = [
        {"title": "Bosch baut in Abstatt 750 Stellen ab",
         "url": "https://www.swr.de/swraktuell/bosch-100.html",
         "context": "Bosch baut in Abstatt 750 Stellen ab."},
        {"title": "Bosch baut in Abstatt 750 Stellen ab",
         "url": "https://www.tagesschau.de/inland/regional/badenwuerttemberg/swr-bosch-100.html",
         "context": "In Abstatt baut Bosch 750 Stellen ab."},
    ]
    assert "requires_two_independent_publishers" in validate_pair({"title": records[0]["title"]}, records)


def test_news_agency_in_author_field_is_normalized_across_feeds():
    records = [
        {"title": "Warnstreik bei Mercedes in Sindelfingen",
         "url": "https://a.example/a", "origin": "dpa / Desk A",
         "context": "Warnstreik bei Mercedes in Sindelfingen"},
        {"title": "Warnstreik bei Mercedes in Sindelfingen",
         "url": "https://b.example/b", "origin": "Redaktion / dpa",
         "context": "Am Standort Sindelfingen beginnt der Warnstreik bei Mercedes"},
    ]
    assert "same_declared_reporting_origin" in validate_pair({"title": records[0]["title"]}, records)


def test_ministerial_succession_evidence_cannot_turn_criticism_into_an_appointment():
    candidate = {"title":"Gotthardt folgt Aiwanger als Wirtschaftsminister"}
    sources = [
        {"title":candidate["title"], "url":"https://a.example/1", "context":"Tobias Gotthardt folgt Aiwanger."},
        {"title":"Parteichef und Minister: Freie Wähler bestimmen Nachfolger für Hubert Aiwanger",
         "url":"https://b.example/1", "context":"Tobias Gotthardt rückt an die Spitze des bayerischen Wirtschaftsministeriums."},
    ]
    assert validate_pair(candidate, sources) == []
    sources[1]["title"] = "Gotthardt wird von Wirtschaftsminister Aiwanger kritisiert"
    assert "shared_headline_event_anchor_required" in validate_pair(candidate, sources)
    sources[1]["title"] = "Aiwanger folgt Gotthardt als Wirtschaftsminister"
    sources[1]["context"] = "Hubert Aiwanger folgt Tobias Gotthardt."
    assert "appointment_subject_not_independently_confirmed" in validate_pair(candidate, sources)
