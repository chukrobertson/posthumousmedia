"""Bibliographically bounded seed catalogue for the esoteric text archive.

These records are pointers, not assertions that a modern web transcription is
identical with an ancient archetype. Full text is imported only from the small
Project Gutenberg allow-list at the bottom of this file.
"""

from studio.models import AncientSource, AncientText


CATALOG_SOURCES = [
    {
        'name': 'Project Gutenberg',
        'slug': 'project-gutenberg',
        'kind': AncientSource.KIND_LIBRARY,
        'homepage_url': 'https://www.gutenberg.org/',
        'watch_url': 'https://www.gutenberg.org/cache/epub/feeds/today.rss',
        'license_note': (
            'Project Gutenberg editions are public domain in the United States. '
            'Retain the ebook number, edition credits, and territorial warning.'
        ),
    },
    {
        'name': 'Internet Sacred Text Archive',
        'slug': 'internet-sacred-text-archive',
        'kind': AncientSource.KIND_LIBRARY,
        'homepage_url': 'https://sacred-texts.com/',
        'watch_url': '',
        'active': False,
        'license_note': (
            'Catalogue and comparison source. Underlying historical works may be public '
            'domain, but do not copy the site transcription without confirming its terms.'
        ),
    },
    {
        'name': 'Esoteric Archives',
        'slug': 'esoteric-archives',
        'kind': AncientSource.KIND_LIBRARY,
        'homepage_url': 'https://www.esotericarchives.com/',
        'watch_url': '',
        'active': False,
        'license_note': (
            'Scholarly comparison source maintained by Joseph H. Peterson. Modern digital '
            'editions and commentary may be copyrighted; catalogue links only unless licensed.'
        ),
    },
    {
        'name': 'Science History Institute Digital Collections',
        'slug': 'science-history-institute',
        'kind': AncientSource.KIND_LIBRARY,
        'homepage_url': 'https://digital.sciencehistory.org/',
        'watch_url': 'https://digital.sciencehistory.org/works/pc289j53n',
        'license_note': (
            'Item-level rights govern reuse. The 1618 Atalanta Fugiens scan is marked '
            'Public Domain; preserve the institute credit line and item identifier.'
        ),
    },
    {
        'name': 'British Library Archives and Manuscripts',
        'slug': 'british-library-manuscripts',
        'kind': AncientSource.KIND_LIBRARY,
        'homepage_url': 'https://searcharchives.bl.uk/',
        'watch_url': '',
        'active': False,
        'license_note': (
            'Catalogue metadata and manuscript references only. Apply the British Library '
            'rights statement for each image or digital surrogate.'
        ),
    },
    {
        'name': 'Furnace and Fugue',
        'slug': 'furnace-and-fugue',
        'kind': AncientSource.KIND_LIBRARY,
        'homepage_url': 'https://furnaceandfugue.org/',
        'watch_url': 'https://furnaceandfugue.org/',
        'license_note': (
            'Scholarly digital edition of Atalanta Fugiens. Preserve contributor credits '
            'and verify the license of transcriptions, translations, recordings, and essays.'
        ),
    },
    {
        'name': 'Internet Archive',
        'slug': 'internet-archive-library',
        'kind': AncientSource.KIND_LIBRARY,
        'homepage_url': 'https://archive.org/',
        'watch_url': '',
        'active': False,
        'license_note': (
            'Holding and scan catalogue. Public availability is not by itself permission '
            'to reuse; preserve item metadata and verify the rights of each edition.'
        ),
    },
    {
        'name': 'Sefaria',
        'slug': 'sefaria',
        'kind': AncientSource.KIND_LIBRARY,
        'homepage_url': 'https://www.sefaria.org/',
        'watch_url': '',
        'active': False,
        'license_note': (
            'Text and translation licenses vary by edition. Record the named version and '
            'license before importing; never treat one Zohar translation as the whole tradition.'
        ),
    },
]


def _work(source_slug, external_id, title, tradition, period, genre, source_url,
          attribution_note, language='', provenance='', record_type=AncientText.RECORD_WORK,
          hermes=True):
    return {
        'source_slug': source_slug,
        'external_id': external_id,
        'title': title,
        'record_type': record_type,
        'tradition': tradition,
        'language': language,
        'period': period,
        'genre': genre,
        'provenance': provenance,
        'attribution_note': attribution_note,
        'source_url': source_url,
        'hermes': hermes,
    }


CATALOG_WORKS = [
    _work('internet-sacred-text-archive', 'hermetic-museum-waite-1893',
          'The Hermetic Museum, Restored and Enlarged', 'European alchemy',
          'Latin compendium 1678; A. E. Waite English edition 1893', 'Alchemical compendium',
          'https://sacred-texts.com/alc/hermmuse/index.htm',
          'The 1625 Musaeum Hermeticum contained nine authors and twelve tracts; the enlarged '
          '1678 edition contained twenty-one tracts. This record names Waite’s two-volume English edition.',
          'Latin; English translation', record_type=AncientText.RECORD_COLLECTION),
    _work('internet-sacred-text-archive', 'rosarium-philosophorum-1550',
          'Rosarium Philosophorum (Rosary of the Philosophers)', 'European alchemy',
          'First printed 1550; materials have earlier transmission histories', 'Illustrated alchemical florilegium',
          'https://sacred-texts.com/alc/ros/index.htm',
          'Anonymous compilation. The famous twenty woodcuts and the textual witnesses must be '
          'kept distinct from later Jungian interpretations.', 'Latin; later translations',
          record_type=AncientText.RECORD_TEXTUAL_FAMILY),
    _work('internet-sacred-text-archive', 'twelve-keys-basil-valentine',
          'The Twelve Keys attributed to Basil Valentine', 'European alchemy',
          'First published by Johann Thölde in 1599', 'Emblematic alchemical tract',
          'https://sacred-texts.com/alc/twelve.htm',
          'Basil Valentine is a pseudonymous or legendary attribution; Johann Thölde is closely '
          'associated with the text’s publication. Do not present Valentine as securely historical.',
          'German; Latin and English translations'),
    _work('science-history-institute', 'pc289j53n', 'Atalanta Fugiens',
          'European alchemy', 'Michael Maier, 1617; this witness 1618',
          'Multimedia emblem book: image, Latin discourse, epigram, and three-part fugue',
          'https://digital.sciencehistory.org/works/pc289j53n',
          'Authored by Michael Maier. A text-only import is incomplete because music and image '
          'are constitutive parts of each of its fifty emblems.', 'Latin',
          'Science History Institute public-domain scan of the 1618 Oppenheim edition',
          AncientText.RECORD_MANUSCRIPT),
    _work('british-library-manuscripts', 'Harley-MS-3469', 'Splendor Solis — Harley MS 3469',
          'European alchemy', 'Manuscript dated 1582; textual tradition earlier in the 16th century',
          'Illuminated alchemical manuscript',
          'https://searcharchives.bl.uk/catalog/040-001616146',
          'Traditionally associated with Salomon Trismosin, but authorship is not secure. This '
          'record is specifically the British Library witness with twenty-two miniatures.',
          'German and Latin', 'British Library, Harley MS 3469', AncientText.RECORD_MANUSCRIPT),
    _work('project-gutenberg', 'PG-14209', 'The Kybalion', 'New Thought and modern Hermeticism',
          '1908', 'Modern occult philosophy', 'https://www.gutenberg.org/ebooks/14209',
          'Published pseudonymously by “Three Initiates,” commonly attributed to William Walker '
          'Atkinson. It is a twentieth-century New Thought synthesis, not an ancient Hermetic text.',
          'English'),
    _work('project-gutenberg', 'PG-72679', 'The Lesser Key of Solomon — de Laurence Goetia edition',
          'Solomonic ritual magic', 'Textual family compiled in the 17th century; this edition 1916',
          'Grimoire edition', 'https://www.gutenberg.org/ebooks/72679',
          'The Lemegeton is a five-part manuscript family. Gutenberg 72679 is L. W. de Laurence’s '
          '1916 Goetia-focused edition, not a neutral edition of the entire family.', 'English',
          record_type=AncientText.RECORD_TEXTUAL_FAMILY),
    _work('esoteric-archives', 'clavicula-salomonis', 'Clavicula Salomonis (Key of Solomon) textual family',
          'Solomonic ritual magic', 'Manuscripts chiefly 15th–18th centuries', 'Grimoire textual family',
          'https://www.esotericarchives.com/solomon/ksol.htm',
          'Pseudepigraphically attributed to Solomon. “Greater Key” is a later label, and the '
          'Mathers edition conflates readings from several manuscripts.', 'Greek, Latin, Italian, French, Hebrew, English',
          record_type=AncientText.RECORD_TEXTUAL_FAMILY),
    _work('esoteric-archives', 'abramelin', 'The Book of Abramelin textual tradition',
          'Jewish-Christian ritual magic', 'Earliest known German manuscripts circa 1608; narrative claims 1458',
          'Grimoire textual family', 'https://www.esotericarchives.com/abramelin/',
          'Attributed within the narrative to Abraham of Worms. The often-repeated date 1458 is '
          'internal to the story, not the date of the surviving manuscripts.', 'German; later French and English',
          record_type=AncientText.RECORD_TEXTUAL_FAMILY),
    _work('internet-archive-library', 'picatrix-warburg', 'Ghāyat al-Ḥakīm / Picatrix textual tradition',
          'Arabic and Latin astral magic', 'Arabic work circa 10th–11th century; Latin translation 13th century',
          'Astral magic and talismanic philosophy', 'https://archive.org/search?query=title%3Apicatrix',
          'Anonymous Arabic compilation later attributed to al-Majrīṭī. Picatrix names the Latin '
          'translation; Arabic, Latin, and modern translations must remain separate editions.',
          'Arabic; Latin; modern translations', record_type=AncientText.RECORD_TEXTUAL_FAMILY),
    _work('internet-archive-library', 'galdrabok', 'Galdrabók — Lbs 143 8vo',
          'Icelandic learned and folk magic', 'Manuscript compiled chiefly in the 16th–17th centuries',
          'Icelandic grimoire manuscript', 'https://archive.org/search?query=Galdrabok',
          'A specific Icelandic manuscript compiled by several hands, not a timeless book of '
          'uncontextualized “Viking magic.” Modern English translations may be copyrighted.',
          'Icelandic; some Latin', 'National and University Library of Iceland, Lbs 143 8vo',
          AncientText.RECORD_MANUSCRIPT),
    _work('esoteric-archives', 'heptameron', 'Heptameron attributed to Pietro d’Abano',
          'Christian ritual magic', 'First printed in the 16th century', 'Planetary and angelic ritual manual',
          'https://www.esotericarchives.com/solomon/heptamer.htm',
          'The attribution to the medieval physician Pietro d’Abano is pseudepigraphic; the work '
          'appears in print centuries after his death.', 'Latin; English translation'),
    _work('internet-archive-library', 'pgm-corpus', 'Greek Magical Papyri (PGM)',
          'Greco-Egyptian ritual practice', 'Manuscripts roughly 2nd century BCE–5th century CE',
          'Modern scholarly corpus of papyrus spells, hymns, recipes, and rituals',
          'https://archive.org/search?query=%22Greek+Magical+Papyri%22',
          'PGM is a modern editorial numbering system for many papyri, not one ancient book. The '
          'standard Betz English translation remains copyrighted; import only licensed editions.',
          'Greek, Demotic Egyptian, Coptic', record_type=AncientText.RECORD_COLLECTION),
    _work('esoteric-archives', 'ars-notoria', 'Ars Notoria textual family',
          'Solomonic and scholastic ritual magic', 'Developed across 12th–14th-century manuscripts',
          'Prayer, diagram, and ritual knowledge system',
          'https://www.esotericarchives.com/notoria/notoria.htm',
          'A changing medieval textual family with multiple recensions, not one fixed thirteenth-century book.',
          'Latin; later English', record_type=AncientText.RECORD_TEXTUAL_FAMILY),
    _work('sefaria', 'zohar', 'Zohar textual corpus', 'Kabbalah',
          'Core circulated in late 13th-century Castile; later layers and supplements',
          'Mystical commentary and narrative corpus', 'https://www.sefaria.org/Zohar',
          'Traditionally attributed to Shimon bar Yochai; scholarly attribution centers on Moses '
          'de León and a layered circle of composition. Record each edition and translation separately.',
          'Aramaic; Hebrew; modern translations', record_type=AncientText.RECORD_COLLECTION),
    _work('project-gutenberg', 'PG-76266', 'Pistis Sophia — Horner translation', 'Gnosticism',
          'Underlying works commonly dated 3rd–4th century CE; English edition 1924',
          'Gnostic dialogue and cosmology', 'https://www.gutenberg.org/ebooks/76266',
          'Anonymous Coptic work surviving in the Askew Codex, probably translated from Greek. '
          'This record is George Horner’s 1924 English translation with Francis Legge’s introduction.',
          'Coptic; English translation', 'Askew Codex / British Library Add MS 5114',
          AncientText.RECORD_MANUSCRIPT),
    _work('internet-archive-library', 'chaldean-oracles', 'Chaldean Oracles — surviving fragments',
          'Middle Platonism and theurgy', '2nd century CE', 'Fragmentary Greek hexameter oracles',
          'https://archive.org/search?query=%22Chaldean+Oracles%22',
          'The work survives only in quotations by later Platonists. “Chaldean” does not make it '
          'a translated Babylonian tablet; editions reconstruct a Greek fragmentary corpus.',
          'Ancient Greek; modern translations', record_type=AncientText.RECORD_TEXTUAL_FAMILY),
    _work('project-gutenberg', 'PG-54824', 'The Secret Doctrine — Volume I', 'Theosophy',
          'Original work 1888; this third-edition text 1893', 'Modern esoteric synthesis',
          'https://www.gutenberg.org/ebooks/54824',
          'Authored by Helena P. Blavatsky. Its claims about ancient cultures should be represented '
          'as Theosophical doctrine, not archaeological or scientific consensus.', 'English'),
    _work('project-gutenberg', 'PG-54488', 'The Secret Doctrine — Volume II', 'Theosophy',
          'Original work 1888; this third-edition text 1893', 'Modern esoteric synthesis',
          'https://www.gutenberg.org/ebooks/54488',
          'Authored by Helena P. Blavatsky. Preserve the edition and distinguish its racial cosmology '
          'from scientific anthropology and from the traditions it appropriates.', 'English'),
    _work('project-gutenberg', 'PG-56880', 'The Secret Doctrine — Volume III', 'Theosophy',
          'Posthumous third volume published 1897', 'Posthumously edited esoteric writings',
          'https://www.gutenberg.org/ebooks/56880',
          'Posthumously assembled and edited by Annie Besant and G. R. S. Mead; it is not part of '
          'the same authorially published 1888 two-volume state.', 'English'),
    _work('project-gutenberg', 'PG-61626', 'The Secret Doctrine — Volume IV (index)', 'Theosophy',
          'Index volume to the expanded edition', 'Index and reference apparatus',
          'https://www.gutenberg.org/ebooks/61626',
          'Index to the expanded four-volume edition, not a fourth authored doctrinal volume.', 'English'),
    _work('internet-archive-library', 'pike-magnum-opus-1857', 'Magnum Opus, or the Great Work',
          'Scottish Rite Freemasonry', 'Privately printed 1857; later ritual revisions continued',
          'Degree rituals, 4°–32°', 'https://archive.org/search?query=%22Magnum+Opus%22+%22Albert+Pike%22',
          'Albert Pike’s first privately printed revision of Scottish Rite rituals. The date 1884 '
          'belongs to a later phase of revision, not the original Magnum Opus printing.', 'English'),
    _work('internet-sacred-text-archive', 'chymical-wedding-1616',
          'Chymical Wedding of Christian Rosenkreutz', 'Rosicrucianism and alchemy',
          'Published anonymously in 1616', 'Allegorical romance',
          'https://sacred-texts.com/sro/csg/index.htm',
          'Anonymous Rosicrucian manifesto, often associated with Johann Valentin Andreae. '
          'Christian Rosenkreutz is the narrative figure, not a securely historical author.',
          'German; English translation'),

    # Companion works that prevent the requested list from becoming a closed canon.
    _work('internet-sacred-text-archive', 'corpus-hermeticum-mead', 'Corpus Hermeticum',
          'Classical Hermetica', 'Greek treatises circa 1st–3rd century CE', 'Philosophical-religious dialogues',
          'https://sacred-texts.com/chr/herm/index.htm',
          'A collection of Greek treatises by multiple anonymous authors writing under the figure '
          'of Hermes Trismegistus; it is not the work of one historical Egyptian sage.',
          'Ancient Greek; English translation', record_type=AncientText.RECORD_COLLECTION),
    _work('internet-sacred-text-archive', 'asclepius', 'Asclepius (Perfect Discourse)',
          'Classical Hermetica', 'Underlying Greek work circa 2nd–3rd century CE; chiefly Latin survival',
          'Hermetic philosophical dialogue', 'https://sacred-texts.com/chr/herm/index.htm',
          'Part of the philosophical Hermetica. Survives substantially in Latin, with Greek and '
          'Coptic parallels; keep witnesses and translations distinct.', 'Latin, Greek fragments, Coptic'),
    _work('internet-archive-library', 'nag-hammadi-codices', 'Nag Hammadi Codices', 'Gnosticism and early Christianity',
          'Codices copied in the 4th century CE; component works often earlier',
          'Manuscript collection of diverse tractates',
          'https://archive.org/search?query=%22Nag+Hammadi+Codices%22',
          'Thirteen Coptic codices discovered near Nag Hammadi in 1945. This is a library of diverse '
          'works, not one coherent “Gnostic bible”; most modern translations are copyrighted.',
          'Coptic', record_type=AncientText.RECORD_COLLECTION),
    _work('sefaria', 'sefer-yetzirah', 'Sefer Yetzirah textual family', 'Early Jewish mysticism',
          'Composed and transmitted across late antiquity and the early medieval period',
          'Cosmological and linguistic treatise', 'https://www.sefaria.org/Sefer_Yetzirah',
          'Survives in multiple recensions with extensive commentarial traditions. Do not collapse '
          'the Short, Long, Saadian, and Gra versions into one voice.', 'Hebrew; translations',
          record_type=AncientText.RECORD_TEXTUAL_FAMILY),
    _work('sefaria', 'sefer-habahir', 'Sefer ha-Bahir', 'Kabbalah', 'Appeared in Provence in the late 12th century',
          'Early kabbalistic midrash', 'https://www.sefaria.org/Sefer_HaBahir',
          'Anonymous and layered; traditionally attributed to Nehunya ben HaKanah. Import a modern '
          'translation only with its specific license.', 'Hebrew; translations'),
    _work('internet-archive-library', 'testament-of-solomon', 'Testament of Solomon textual tradition',
          'Late antique demonology and magic', 'Composite Greek text, commonly dated across late antiquity',
          'Pseudepigraphic testament and demonological catalogue',
          'https://archive.org/search?query=%22Testament+of+Solomon%22',
          'Pseudepigraphically attributed to Solomon and preserved in divergent Greek manuscripts.',
          'Ancient Greek; translations', record_type=AncientText.RECORD_TEXTUAL_FAMILY),
    _work('esoteric-archives', 'sworn-book-honorius', 'Sworn Book of Honorius (Liber Juratus)',
          'Medieval Christian ritual magic', 'Manuscripts from the 14th century onward',
          'Grimoire textual family', 'https://www.esotericarchives.com/juratus/juratus.htm',
          'Pseudepigraphically attributed to Honorius of Thebes; manuscript variants and later '
          'English witnesses should be catalogued separately.', 'Latin; English',
          record_type=AncientText.RECORD_TEXTUAL_FAMILY),
    _work('internet-sacred-text-archive', 'book-of-enoch-charles', '1 Enoch — R. H. Charles edition',
          'Second Temple Jewish apocalyptic literature', 'Components circa 3rd century BCE–1st century CE',
          'Apocalyptic collection', 'https://sacred-texts.com/bib/boe/index.htm',
          'Composite work preserved complete in Geʽez with Aramaic fragments among the Dead Sea '
          'Scrolls. This catalogue pointer is to an older English edition, not current consensus.',
          'Geʽez, Aramaic fragments, Greek fragments; English translation',
          record_type=AncientText.RECORD_COLLECTION),
    _work('internet-sacred-text-archive', 'orphic-hymns-taylor', 'Orphic Hymns — Thomas Taylor translation',
          'Late antique Greek religion', 'Greek collection commonly dated 2nd–3rd century CE; translation 1792',
          'Liturgical hymn collection', 'https://sacred-texts.com/cla/hoo/index.htm',
          'Anonymous late antique collection transmitted under Orpheus’s name. Thomas Taylor’s '
          'translation is historically important but should not stand in for current philology.',
          'Ancient Greek; English translation', record_type=AncientText.RECORD_COLLECTION),
    _work('internet-archive-library', 'aurora-consurgens', 'Aurora Consurgens', 'European alchemy',
          'Late medieval manuscript tradition', 'Illustrated alchemical treatise',
          'https://archive.org/search?query=%22Aurora+Consurgens%22',
          'Traditionally attributed to Thomas Aquinas, but authorship is disputed. Distinguish the '
          'medieval witnesses from modern Jungian editions and commentary.', 'Latin; translations',
          record_type=AncientText.RECORD_TEXTUAL_FAMILY),
    _work('internet-sacred-text-archive', 'turba-philosophorum', 'Turba Philosophorum', 'Arabic and Latin alchemy',
          'Latin transmission from an Arabic source, circulating by the 13th century',
          'Alchemical dialogue and doxography', 'https://sacred-texts.com/alc/turba/index.htm',
          'Anonymous Latin alchemical dialogue derived from Arabic materials; the named Greek '
          'philosophers are literary authorities rather than verified speakers.', 'Latin from Arabic; English translation'),
    _work('internet-archive-library', 'mutus-liber-1677', 'Mutus Liber', 'European alchemy',
          'First published 1677', 'Wordless alchemical emblem book',
          'https://archive.org/search?query=%22Mutus+Liber%22',
          'Predominantly pictorial; OCR text alone cannot represent the work. Attributed on the '
          'title page to the pseudonym Altus.', 'Latin captions', record_type=AncientText.RECORD_WORK),
    _work('internet-sacred-text-archive', 'book-of-lambspring', 'The Book of Lambspring',
          'European alchemy', 'German poem known from the late 16th century; Latin print 1625',
          'Illustrated emblematic alchemical poem',
          'https://sacred-texts.com/alc/lambspring/index.htm',
          'Published under the pseudonymous figure Lambspring/Lambsprinck; preserve image-text '
          'pairings rather than reducing it to isolated quotations.', 'German, Latin; English translation'),
]


PUBLIC_DOMAIN_GUTENBERG_EDITIONS = {
    'PG-14209': {
        'gutenberg_id': 14209,
        'editor': 'Three Initiates; Project Gutenberg transcription',
        'source_date': '1908; Gutenberg text updated 2024',
    },
    'PG-72679': {
        'gutenberg_id': 72679,
        'editor': 'L. W. de Laurence (1916 edition); Project Gutenberg transcription',
        'source_date': '1916; Gutenberg release 2024',
    },
    'PG-76266': {
        'gutenberg_id': 76266,
        'editor': 'George Horner, translator; Francis Legge, introduction',
        'source_date': '1924; Gutenberg release 2025',
    },
    'PG-54824': {
        'gutenberg_id': 54824,
        'editor': 'H. P. Blavatsky; Annie Besant and G. R. S. Mead, third-edition editors',
        'source_date': '1893; Gutenberg edition updated 2020',
    },
    'PG-54488': {
        'gutenberg_id': 54488,
        'editor': 'H. P. Blavatsky; Annie Besant and G. R. S. Mead, third-edition editors',
        'source_date': '1893; Gutenberg edition updated 2020',
    },
    'PG-56880': {
        'gutenberg_id': 56880,
        'editor': 'H. P. Blavatsky; posthumously edited by Annie Besant and G. R. S. Mead',
        'source_date': '1897; Gutenberg release 2018',
    },
    'PG-61626': {
        'gutenberg_id': 61626,
        'editor': 'Annie Besant and G. R. S. Mead, editors',
        'source_date': 'expanded-edition index; Gutenberg release 2020',
    },
}
