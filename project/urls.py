from django.urls import path, re_path
from . import views

urlpatterns = [
    path('', views.index, name='index'),
    path('about/', views.about, name='about'),
    path('checkout/', views.checkout, name='checkout'),
    path('delivery/', views.delivery, name='delivery'),
    path('contacts/', views.contacts, name='contacts'),
    path('faq/', views.faq, name='faq'),
    path('refund/', views.refund_page, name='refund'),
    path('terms/', views.terms, name='terms'),
    path('policy/', views.policy, name='policy'),
    path(
        'unsubscribe/preview/',
        views.newsletter_unsubscribe_preview,
        name='newsletter_unsubscribe_preview',
    ),
    path(
        'unsubscribe/<uuid:token>/',
        views.newsletter_unsubscribe,
        name='newsletter_unsubscribe',
    ),
    path('success/', views.success, name='success'),
    path('robots.txt', views.robots_txt, name='robots_txt'),
    path('llms.txt', views.llms_txt, name='llms_txt'),
    re_path(r'^(?P<key>[a-f0-9]{32})\.txt$', views.indexnow_key_file, name='indexnow_key'),
    path('feeds/google-merchant.xml', views.google_merchant_feed, name='google_merchant_feed'),
    path('feeds/rozetka.xml', views.rozetka_feed, name='rozetka_feed'),
    re_path(
        r'^feeds/rozetka-img/(?P<kind>[pg])(?P<pk>\d+)\.(?P<ext>webp|jpe?g|png|gif)$',
        views.rozetka_image,
        name='rozetka_image',
    ),
    path(
        'google67459f697e641b7f.html',
        views.google_site_verification_file,
        name='google_site_verification_file',
    ),
    re_path(
        r'^(?P<filename>tiktok[A-Za-z0-9]+\.txt)$',
        views.tiktok_site_verification_file,
        name='tiktok_site_verification_file',
    ),
]
