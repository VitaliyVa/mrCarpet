from django.urls import path, re_path
from . import views
from .topic_landings import TOPICS


urlpatterns = [
    path('', views.catalog, name='catalog'),
    path('collection/', views.all_collection, name='all_collection'),
    path('favourites/', views.favourites, name='favourites'),
    path('categorie/<str:slug>/', views.catalog_detail, name='categorie'),
    path('rozmir/<str:size>/', views.size_landing, name='size_landing'),
    re_path(
        r'^(?P<slug>' + '|'.join(TOPICS) + r')/$', views.topic_landing, name='topic_landing'
    ),
    path('product/<str:slug>/', views.product, name='product'),
    path('product/<str:slug>/ar-glb/', views.product_ar_glb, name='product_ar_glb'),
    path('stock/', views.stock, name='stock'),
    path('api/search/', views.search_products, name='search_products'),
]
