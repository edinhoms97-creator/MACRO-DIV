import unittest

from macrodiv.groups import filter_groups, normalize_group_criteria


class GroupFilterTests(unittest.TestCase):
    def setUp(self):
        self.items = [
            {'url': 'https://www.facebook.com/groups/1/', 'name': 'Vendas São Paulo', 'members': 1200, 'postableNow': True, 'type': 'sale'},
            {'url': 'https://www.facebook.com/groups/2/', 'name': 'Tecnologia', 'members': 50, 'postableNow': False, 'type': 'normal'},
            {'url': 'https://www.facebook.com/groups/3/', 'name': 'Vendas Rio', 'members': None, 'postableNow': None, 'type': 'unknown'},
        ]

    def test_filters_and_sorting(self):
        result = filter_groups(self.items, keyword='vendas', min_members=100, postable_only=True, type_filter='sale')
        self.assertEqual([item['url'] for item in result], [self.items[0]['url']])
        result = filter_groups(self.items, sort='members')
        self.assertEqual(result[0]['members'], 1200)
        self.assertEqual(result[-1]['members'], None)

    def test_any_term_and_unknown_type(self):
        result = filter_groups(self.items, keyword='tecnologia, rio', match='any', type_filter='unknown')
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['name'], 'Vendas Rio')

    def test_postable_tri_state_does_not_treat_unknown_as_no(self):
        yes = filter_groups(self.items, postable_filter='yes')
        no = filter_groups(self.items, postable_filter='no')
        self.assertEqual([item['name'] for item in yes], ['Vendas São Paulo'])
        self.assertEqual([item['name'] for item in no], ['Tecnologia'])
        self.assertEqual(len(filter_groups(self.items, postable_filter='all')), 3)
        criteria = normalize_group_criteria({'postable_filter': 'no', 'postable_only': True})
        self.assertFalse(criteria['postable_only'])
        self.assertEqual(criteria['postable_filter'], 'no')

    def test_invalid_postable_and_type_filters_are_rejected(self):
        with self.assertRaises(ValueError):
            filter_groups(self.items, postable_filter='perhaps')
        with self.assertRaises(ValueError):
            filter_groups(self.items, type_filter='invalid')


if __name__ == '__main__':
    unittest.main()
